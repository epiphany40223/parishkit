"""The fake curl: what ``FakeHost.run`` answers a curl call with.

The host-tooling spec's Testing (The host boundary). It models none of
curl's flags: each call is answered with the next of ``scripted``, a
test's ``Download``: its exit status and its output (curl's words, then
the HTTP code ``-w`` writes last), or a stop or what the call raises,
and the file it wrote at ``-o``, if any, put there as another program
would (``place``), over a regular file already there, as curl's ``-o``
truncates one (or, ``fresh``, as a new file of its own, 0644, where a
curl that did not write in place would leave one). What the flags do
is tier P's to prove, against the real curl; that the call has them is
the pinned argument list's (``test_download.py``). A call with nothing
scripted is answered with ``defaults``' download for its URL, a test's
ordinary one (the installer's fixtures' release.json); a call for any
other URL fails the test.
Part of the fake host's harness, held to the structural rules.
"""

from dataclasses import dataclass, field

from .fakeprogram import Outcome, ended


@dataclass(frozen=True)
class Download:
    """One curl call's scripted end: ``outcome`` (status and output, or
    a stop or what it raises), and the bytes it wrote at ``-o``, None
    for no file, written in place unless ``fresh``."""

    outcome: Outcome
    body: bytes | None = None
    fresh: bool = False


def scripted(status=0, said=b"", code=b"200", body=None, fresh=False, **ends):
    """A ``Download`` of status ``status`` whose output is curl's words
    ``said``, then the code ``code``, writing ``body`` (``fresh``, a new
    file); ``ends`` are ``Outcome``'s others (``timed_out``,
    ``overflowed``, ``raises``)."""
    return Download(Outcome(status, said + code, **ends), body, fresh)


@dataclass
class FakeCurl:
    """The scripted downloads, the calls made of curl, and ``place``, the
    fake filesystem's way for another program to make a file."""

    place: object
    scripted: list = field(default_factory=list)
    calls: list = field(default_factory=list)
    defaults: dict = field(default_factory=dict)

    def __call__(self, argv, call):
        """Answer one call with the next scripted download, else its
        URL's default one."""
        self.calls.append(tuple(argv))
        if not self.scripted and argv[-1] not in self.defaults:
            raise AssertionError(f"no download is scripted for {argv[-1]}")
        answer = self.scripted.pop(0) if self.scripted else self.defaults[argv[-1]]
        if answer.body is not None:
            how = {"mode": 0o644, "fresh": True} if answer.fresh else {"truncate": True}
            self.place(argv[argv.index("-o") + 1], answer.body, **how)
        return ended(answer.outcome, call)
