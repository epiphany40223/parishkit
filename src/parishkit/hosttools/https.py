"""The site asked through its own proxy, over HTTPS (HT-R-027, #3661).

``check`` asks for one page of the site as a visitor would, by its public
name and with its certificate checked, but always of this host
(``page_call``): so it says whether the site's own proxy, its certificate
and the application behind it serve, and nothing of DNS or of a router.
Only HTTP 200 is an answer. A redirect is not, nor is a 503, which a
proxy's maintenance page is too.

A caller says how long to go on trying, how far apart, and what to do
before each wait: a site just started may need a moment, and a new
site's first certificate minutes.

Pure logic: ``check`` takes ``run`` (a ``flow.Run``'s ``plain_run``) and
the supervisor whose wait a signal ends.
"""

import re

from . import download, names
from .layout import ROOT
from .output import reason
from .supervise import program_answer

# Where the site's own proxy is found: this host.
LOOPBACK = "127.0.0.1"
# A site's page: its name (``names.public`` judges it), any port, and a
# path, whose slash is ``layout.ROOT``'s, as no other module may write one.
PAGE = re.compile(rf"https://([a-z0-9.-]+)(?::([1-9][0-9]{{0,4}}))?{ROOT}.*")
# What curl's exit statuses say here (curl(1), EXIT CODES); any other is
# "it gave no answer", and curl's own words follow each.
WORDS = {
    7: "nothing on this server accepts HTTPS connections; its web proxy "
    "(Caddy) may be stopped",
    28: f"it did not answer within {download.REACH_TIME} s",
    **dict.fromkeys(
        download.TLS,
        "the secure (TLS) connection failed: the certificate may be missing, "
        "expired, for another name, or not one this server trusts",
    ),
}


def page_call(what, url):
    """The call that asks for the page ``url`` of this host's own site: a
    GET that keeps nothing (``download.kept_nowhere``), the connection made
    to ``LOOPBACK`` whatever the name's DNS says, with the certificate
    still checked for the name. ``ValueError`` for a ``url`` not of
    ``PAGE``'s form, or whose name is no public one."""
    found = PAGE.fullmatch(url) if isinstance(url, str) else None
    port = int(found[2] or 443) if found else 0
    if not (1 <= port <= 65535 and names.public(found[1])):
        raise ValueError(f"{what}: not a page of a site by its public name")
    resolved = f"{found[1]}:{port}:{LOOPBACK}"
    return download.kept_nowhere(what, url, "--resolve", resolved)


def asks_page(argv):
    """Whether ``argv`` is exactly the call that ``page_call`` makes for some
    site's page: so a product's check of every call can allow that one use
    of curl, and no other."""
    try:
        return bool(argv) and page_call("a page", argv[-1]).argv == tuple(argv)
    except ValueError:
        return False


def check(run, supervisor, url, wait, gap, waiting):
    """Ask for ``url`` (``https://NAME/PATH``, with a port if not 443) until
    it answers 200: return None, or why it did not, in words.

    It tries again ``gap`` seconds after each failure, but starts no try
    more than ``wait`` seconds after the first, so it takes at most
    ``wait`` and one call's limit. ``waiting`` is called with the reason
    before each wait. ``ValueError`` for a URL that is not a site's page; a
    signal ends the wait or the call (``Interrupted``)."""
    call = page_call(f"asking for {url}", url)
    now = supervisor.syscalls.now
    begun, tries = now(), 0
    while why := _failure(run, call):
        tries += 1
        elapsed = now() - begun
        if elapsed + gap > wait:
            return f"{url} failed the check: {why}. Tries: {tries}, in {elapsed:.0f} s."
        waiting(f"{url} is not ready yet: {why}. Trying again in {gap:g} s.")
        supervisor.pause(now() + gap)
    return None


def _failure(run, call):
    """Ask once: None for HTTP 200, else why it is no answer, in words."""
    try:
        result = run(call)
    except OSError as error:
        return f"curl could not be run ({reason(error)})"
    status, said = program_answer(result, "curl")
    if status == 0 and (found := download.answer(result.output)) and not found[0]:
        if found[1] == "200":
            return None
        why = f"it answered HTTP {found[1]}, not 200"
        if found[1] == "503":
            why += " (a maintenance page, or an application that is not ready)"
        return why
    return f"{WORDS.get(status, 'it gave no answer')} ({said})"
