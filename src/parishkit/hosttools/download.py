"""Downloads, by curl: one bounded, supervised call, and its answer in words.

The host-tooling spec's Layout (``download``) and R-OTH-8. No module of
the tools opens a socket (a structural test holds that): a download is
``/usr/bin/curl``, run as any other program is, under the supervisor,
bounded and interruptible, in the base environment alone (``env=()``:
``PATH`` and ``LC_ALL``), with a fixed argument list (``call``):

- ``-q`` first, so no curlrc is read, and ``--noproxy *``, so no proxy
  is used, whatever got through;
- ``--globoff`` and ``--disallow-username-in-url``: the URL is taken as
  it is, never as a pattern, and never with a user name in it (the
  builder's own guard refuses curl's globbing characters too);
- HTTPS only, redirects included, at most ``REDIRECTS`` of them;
- one deadline over every hop (``--max-time``), ``CONNECT`` seconds for
  each connection, and the most the file may be (``--max-filesize``),
  which ``received`` checks again;
- the system's certificate authorities alone (``layout.CA_BUNDLE``, and
  ``layout.NO_CA_DIR`` in place of curl's own default directory);
- ``--fail``, so an HTTP error is curl's status 22, and ``-w`` writing
  the last response's code after everything else;
- ``-o`` into one of two places (``directory_of``): a plain name in the
  installer's working directory in ``/run`` (``WORK_LIMIT``), or
  cosign's temporary file in its library directory on disk
  (``COSIGN_LIMIT``), which ``durable`` made and curl writes in place
  (``Durable.write_by``). Both are the product's: each function that
  needs them is given its ``layout.Layout`` first (Sync's
  ``paths.LAYOUT``: ``work_dir``, ``lib_dir`` and ``cosign``).

curl's answer is read by one rule (``refusal``): its output ends with
the HTTP code, exactly three digits (``000`` when no response came),
which curl writes last, at its exit; what comes before is curl's own
words, its error line. Only status 0 with the output exactly ``200``
succeeds (R-REF-10). Every other end refuses (``Failed``) in the words
of its class of curl's statuses (``CLASSES``), with curl's own first
line after them, shown bounded.

Before each call into the working directory ``fetch`` removes whatever
is at the output's name, so no file an earlier, failed try left (a
partial one, after 63 or 28) is ever read as this one's; ``-o`` follows
a link, and nothing is left at the name for it to follow. A 200 with an
empty body still gives a file: curl makes an empty one ("force creation
of an empty output file", its ``post_per_transfer``), so a file missing
after it refuses. cosign's temporary file is fresh, made exclusively
for this one call, so ``get`` removes nothing first: it must be there
for curl to write into, and ``write_by`` checks that curl did.

Pure logic: ``fetch`` and ``get`` take ``run`` (a host's), and
``fetch`` and ``received`` the ``durable`` store they remove and read
through, so all of it is tested against the fake curl of the tests'
harness.
"""

import errno
import re

from . import supervise
from .durable import NOT_REGULAR, leftover_of
from .layout import CA_BUNDLE, CURL, DEV_NULL, NO_CA_DIR, Layout
from .output import reason, shown
from .supervise import Call

# The longest a download may take in all, in seconds, and its URL: the
# builder's own bounds (R-REF-14). Each connection gets ``CONNECT``
# seconds; at most ``REDIRECTS`` redirects are followed.
TOTAL_LIMIT = 900
URL_LIMIT = 2048
# The most bytes a download into the working directory may be: /run is a
# small RAM tmpfs that systemd, Podman and the locks share (R-PROC-22),
# and release.json is 64 KiB. cosign goes to a trusted directory on
# disk instead, its temporary file there at most ``COSIGN_LIMIT`` bytes:
# cosign v3.1.6's cosign-linux-amd64 is 147,143,814 bytes (its arm64
# one 137,823,539), so 256 MiB leaves room for a later release. The
# disk check counts it on that directory's filesystem (``preflight.disk``).
WORK_LIMIT = 16 << 20
COSIGN_LIMIT = 256 << 20
# What each read of a download asks for: a read allocates what it asks.
CHUNK = 64 << 10
CONNECT = 10
REDIRECTS = 5
# The call's limit is curl's own ``--max-time`` and this much more, so
# curl's own end at its deadline (status 28), in its words, comes first;
# the supervisor's limit is the backstop.
MARGIN = 10
GRACE = 10.0
# A request that keeps nothing (``kept_nowhere``): the longest it may take
# in all, in seconds.
REACH_TIME = 20

# A URL the builder takes: HTTPS, then printable ASCII with no space,
# and none of curl's globbing characters (``[ ] { }``) or ``\``.
URL = re.compile(r"https://[!-Z^-z|~]+")
# curl's output: its words, then the HTTP code, exactly three digits.
ANSWER = re.compile(rb"(.*?)(?<![0-9])([0-9]{3})", re.DOTALL)

# curl's exit statuses for a secure (TLS) connection that failed, or a
# certificate this host does not trust (curl(1), EXIT CODES): a class of
# their own here, and in the platform checks' reach of an endpoint.
TLS = (35, 51, 53, 54, 58, 59, 60, 77, 83, 90, 91)
# curl's exit statuses (curl(1), EXIT CODES), by class, and what each
# class says, after ``_failed``'s "Could not download WHAT from URL: ".
# Any other is ``OTHER``. ``{http}`` is the HTTP code, ``{limit}`` the
# most bytes.
CLASSES = (
    ((6,), "this host could not resolve the server's name; check its DNS settings"),
    (
        (7,),
        "this host could not connect to the server; check that it reaches the "
        "internet over HTTPS directly (the installer uses no proxy)",
    ),
    (
        (28,),
        "it did not finish within its time limits ({total} s in all, "
        f"{CONNECT} s to connect); curl gave up after {{elapsed:.1f}} s",
    ),
    (
        TLS,
        "the secure (TLS) connection failed, or the server's certificate is "
        f"not one this host's certificate authorities ({CA_BUNDLE}) "
        "trust, as when a proxy or firewall intercepts HTTPS",
    ),
    ((22,), "the server answered {http}"),
    (
        (1, 47),
        f"it was redirected more than {REDIRECTS} times, or to an address "
        "that is not HTTPS",
    ),
    ((63,), "it is larger than {limit} bytes"),
    (
        (23, 26, 27),
        "this host could not write the download into {where}, or ran short of memory",
    ),
    (
        (16, 18, 52, 55, 56, 92),
        "the connection failed before the whole file came",
    ),
)
OTHER = "curl failed with status {status}"


class Failed(Exception):
    """A download that did not give its file, in words; ``status`` is
    curl's (None if it gave none) and ``http`` the HTTP code it read."""

    def __init__(self, text, status=None, http=None):
        super().__init__(text)
        self.status = status
        self.http = http


def call(layout, what, url, output, limit, total):
    """The call that downloads ``url`` into ``output``: at most ``limit``
    bytes within ``total`` seconds, with the fixed argument list above.

    Its guards are the flow's own (``ValueError``, R-REF-14): ``url``
    as ``URL`` says, of at most ``URL_LIMIT`` characters; ``output`` and
    ``limit`` as ``directory_of`` says, in the product's ``layout``;
    ``total`` at most ``TOTAL_LIMIT``; whole numbers.
    """
    return _call(layout, what, url, output, limit, total)[0]


def downloads(layout, argv):
    """Whether ``argv`` is exactly the call that ``call`` makes for some
    download into one of the ``layout``'s two places: so a product's check
    of every call can allow no other use of curl."""
    options = ("-o", "--max-filesize", "--max-time")
    try:
        output, limit, total = (argv[argv.index(each) + 1] for each in options)
        given = (argv[-1], output, int(limit), int(total))
        return call(layout, "a download", *given).argv == tuple(argv)
    except (ValueError, IndexError):
        return False


def _call(layout, what, url, output, limit, total):
    """``call``'s call, and the directory its output is in (``directory_of``,
    read once), as a tuple."""
    _given(layout)
    _url(what, url)
    where = directory_of(layout, what, output, limit)
    if not (type(total) is int and 1 <= total <= TOTAL_LIMIT):
        raise ValueError(f"{what}: {total!r} is not 1 to {TOTAL_LIMIT} seconds")
    argv = (
        *(str(CURL), "-q", "--noproxy", "*"),
        *("--proto", "=https", "--proto-redir", "=https"),
        *("--globoff", "--disallow-username-in-url"),
        *("--location", "--max-redirs", str(REDIRECTS)),
        *("--max-time", str(total), "--connect-timeout", str(CONNECT)),
        *("--max-filesize", str(limit)),
        *("--cacert", str(CA_BUNDLE), "--capath", str(NO_CA_DIR)),
        *("--fail", "--silent", "--show-error"),
        *("-w", "%{http_code}", "-o", str(output), url),
    )
    return Call(what, argv, total + MARGIN, GRACE, env=()), where


def _url(what, url):
    """Refuse (``ValueError``) a URL curl may not be given: ``URL``'s
    form, of at most ``URL_LIMIT`` characters."""
    if not (isinstance(url, str) and len(url) <= URL_LIMIT and URL.fullmatch(url)):
        raise ValueError(f"{what}: not a URL curl may be given: {shown(url)}")


def reach_call(what, url):
    """The call that asks ``url`` for its headers alone, for the platform
    checks' reach of an endpoint (``platforms.reach``): the argument list
    above, but ``--head``, no redirect followed, no ``--fail`` (any HTTP
    answer is one) and nothing kept (``-o /dev/null``), within
    ``REACH_TIME`` seconds. ``url`` is held to ``URL`` (``ValueError``)."""
    return kept_nowhere(what, url, "--head")


def kept_nowhere(what, url, *options):
    """The call that asks ``url``, with ``options``, and keeps nothing of
    the answer but its HTTP code: ``reach_call``'s, and the site check's
    (``https.page_call``)."""
    _url(what, url)
    argv = (
        *(str(CURL), "-q", "--noproxy", "*", "--proto", "=https"),
        *("--globoff", "--disallow-username-in-url", *options),
        *("--max-time", str(REACH_TIME), "--connect-timeout", str(CONNECT)),
        *("--cacert", str(CA_BUNDLE), "--capath", str(NO_CA_DIR)),
        *("--silent", "--show-error", "-o", str(DEV_NULL)),
        *("-w", "%{http_code}", url),
    )
    return Call(what, argv, REACH_TIME + MARGIN, GRACE, env=())


def answer(output):
    """curl's output read by the one rule: its words and the HTTP code
    it wrote last (``000`` when no response came), or None if the output
    has another form."""
    found = ANSWER.fullmatch(output or b"")
    return (found[1], found[2].decode()) if found else None


def directory_of(layout, what, output, limit):
    """The directory a download into ``output`` of at most ``limit``
    bytes goes to, once both are what one of its two places in the
    product's ``layout`` takes (``ValueError`` otherwise): cosign's
    temporary file in ``layout.lib_dir``, exactly as ``durable`` names it
    (``.cosign.TOKEN.tmp``), at most ``COSIGN_LIMIT`` bytes; or else a
    plain name in ``layout.work_dir`` (``name_of``), at most
    ``WORK_LIMIT``. The path rebuilt from the name must be ``output``
    itself, so nothing reaches another directory."""
    _given(layout)
    lib_dir, work_dir = layout.lib_dir, layout.work_dir
    name = str(output)[len(str(lib_dir)) + 1 :]
    made = lib_dir / name
    if leftover_of(name) == layout.cosign.name and str(made) == str(output):
        where, most, why = lib_dir, COSIGN_LIMIT, "cosign's temporary file"
    else:
        name_of(layout, what, output)
        where, most, why = work_dir, WORK_LIMIT, "a RAM tmpfs others share"
    if not (type(limit) is int and 1 <= limit <= most):
        raise ValueError(
            f"{what}: a download into {where}, {why}, is 1 to {most} bytes, "
            f"not {limit!r}"
        )
    return where


def name_of(layout, what, output):
    """``output``'s one plain name in the product's working directory,
    ``layout.work_dir`` (``ValueError`` otherwise): the path rebuilt from
    it is ``output`` itself, and its parent the working directory."""
    _given(layout)
    work_dir = layout.work_dir
    name = str(output)[len(str(work_dir)) + 1 :]
    made = work_dir / name
    if str(made) != str(output) or made.parent != work_dir or name == "..":
        raise ValueError(f"{what}: not a name in {work_dir}: {output!r}")
    return name


def _given(layout):
    """Refuse (``TypeError``) anything but a product's ``layout.Layout``,
    before anything is touched: a download names no product's places of
    its own."""
    if not isinstance(layout, Layout):
        raise TypeError("a download needs its product's layout (layout.Layout)")


def fetch(layout, run, store, work_fd, what, url, output, limit, total):
    """Download ``url`` into ``output`` (``call``) through ``run``, its
    name in the working directory open at ``work_fd`` removed first
    (``store``'s, none there being fine). A download that did not end
    with HTTP 200 raises ``Failed``, in words (``refusal``), and so does
    a removal or a run of curl that fails. An interrupt goes on as
    ``run`` raises it."""
    # The call's guards first, so nothing is removed for a call refused.
    made, where = _call(layout, what, url, output, limit, total)
    try:
        store.unlink_at(work_fd, name_of(layout, what, output))
    except FileNotFoundError:
        pass
    except OSError as error:
        raise Failed(
            f"{_failed(what, url)}: could not remove an earlier try's file "
            f"{shown(str(output))} ({reason(error)})."
        ) from None
    _answered(run, made, what, url, limit, total, where)


def get(layout, run, what, url, output, limit, total):
    """Download ``url`` into cosign's temporary file ``output`` (``call``)
    through ``run``, removing nothing first: the file is the one
    ``durable`` made for curl to write into in place. Any other output,
    one in the working directory included, is refused (``ValueError``):
    a download there goes through ``fetch``, which removes what an
    earlier try left first. A download that did not end with HTTP 200
    raises ``Failed``, in words (``refusal``), and so does a run of curl
    that fails. An interrupt goes on as ``run`` raises it."""
    made, where = _call(layout, what, url, output, limit, total)
    if where != layout.lib_dir:
        raise ValueError(
            f"{what}: get writes only cosign's temporary file in "
            f"{layout.lib_dir}, not {output!r} (fetch downloads into "
            f"{layout.work_dir})"
        )
    _answered(run, made, what, url, limit, total, where)


def _answered(run, made, what, url, limit, total, where):
    """Run the download ``made``, into ``where``, through ``run``: what
    ``fetch`` and ``get`` share. It returns only if curl ended with HTTP
    200; otherwise it raises ``Failed``, in ``refusal``'s words, or with
    the system's reason if curl could not be run."""
    try:
        result = run(made)
    except OSError as error:
        raise Failed(
            f"{_failed(what, url)}: could not run {CURL} ({reason(error)})."
        ) from None
    if supervise.status(result) == 0 and result.output == b"200":
        return
    raise refusal(result, what, url, limit, total, where)


def _failed(what, url):
    """How every ``Failed`` of a download starts: what could not be
    downloaded, from ``url`` shown bounded and plain."""
    return f"Could not download {what} from {shown(url)}"


def refusal(result, what, url, limit, total, where):
    """What a download that did not end with HTTP 200 says (``Failed``).

    The output is read by the one rule: curl's words, then the HTTP code
    last. Stopped by the supervisor, it says so (``supervise.said``);
    ended by a signal, that signal. Status 0 with any other code says
    it, and an output of any other form cannot be read (R-REF-10). Any
    other status says its class's words, and curl's first line; its
    timeout (28) its limits, ``total`` seconds in all, and the time it
    took (R-PROC-1); a failed write (23) ``where`` it went (the
    directory ``directory_of`` gives).
    """
    status = supervise.status(result)
    said = result.output or b""
    words, http = answer(said) or (said, None)
    if status is None:
        why = supervise.said(result, "curl")
    elif status < 0:
        why = f"curl was ended by signal {-status}"
    elif status == 0:
        if words or http is None:
            text = shown(said.decode("utf-8", "replace")) or "nothing"
            why = f"curl's answer could not be read ({text})"
        else:
            why = f"the server answered HTTP {http}, not 200"
    else:
        text = next((w for s, w in CLASSES if status in s), OTHER)
        answered = f"HTTP {http}" if http else "with an HTTP error"
        if not http:
            answered += " (its code could not be read)"
        why = text.format(
            http=answered,
            limit=limit,
            status=status,
            total=total,
            elapsed=result.ended.elapsed,
            where=where,
        )
        lines = words.decode("utf-8", "replace").strip().splitlines()
        if lines:
            why += f"; curl said: {shown(lines[0])}"
    return Failed(f"{_failed(what, url)}: {why}.", status, http)


def received(layout, store, work_fd, name, limit):
    """The bytes of the download ``name`` in the working directory open
    at ``work_fd`` (the product's ``layout.work_dir``, which its refusals
    name), read through descriptors: no link followed, a regular
    file, root's, with one name, and at most ``limit`` bytes, read to
    one more (``Failed`` otherwise, none there included: curl makes a
    file even for an empty body)."""
    _given(layout)
    where = shown(str(layout.work_dir / name))
    try:
        fd = store.open_read_at(work_fd, name)
    except FileNotFoundError:
        raise Failed(f"curl wrote no file at {where}.") from None
    except OSError as error:
        why = {
            NOT_REGULAR: "is not a regular file",
            errno.ELOOP: "is a link, which is never followed",
        }.get(error.errno, f"could not be opened ({reason(error)})")
        raise Failed(f"The download {where} {why}.") from None
    try:
        found = store.fstat(fd)
        if found.st_uid != 0 or found.st_nlink != 1:
            raise Failed(f"The download {where} is not root's alone, with one name.")
        # In chunks, until the file ends or one byte past the limit is in
        # hand (then the next read asks for none).
        data, size = [], 0
        while more := store.read_open(fd, min(CHUNK, limit + 1 - size)):
            data.append(more)
            size += len(more)
    except OSError as error:
        raise Failed(
            f"The download {where} could not be read ({reason(error)})."
        ) from None
    finally:
        store.close(fd)
    if size > limit:
        raise Failed(
            f"The download {where} is larger than {limit} bytes, which curl's "
            "limit should have stopped."
        )
    return b"".join(data)
