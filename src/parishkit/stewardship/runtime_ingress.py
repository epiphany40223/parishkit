"""Stock Caddy configuration with bounded transport and private request logging."""

from ipaddress import ip_address
from urllib.parse import urlsplit

from parishkit.config import ConfigError

from .deployment import DeploymentProfile
from .web.design_tokens import COLORS, RADII, SANS, SHADOW


def production_hostname(configuration):
    """Public ACME ingress requires a DNS hostname on standard HTTPS port 443."""
    origin = urlsplit(configuration.public_origin)
    if (
        configuration.profile is not DeploymentProfile.PRODUCTION
        or origin.scheme != "https"
        or origin.port not in (None, 443)
        or not origin.hostname
        or origin.hostname == "localhost"
        or "." not in origin.hostname
    ):
        raise ConfigError("Production ingress requires a public HTTPS DNS origin.")
    try:
        ip_address(origin.hostname)
    except ValueError:
        return origin.hostname
    raise ConfigError("Production ingress requires a public HTTPS DNS origin.")


# Caddy serves two pages itself, with no help from the application. Both are
# fully self-contained: inline style attributes only (no <style> block, whose
# braces the Caddyfile placeholder syntax would claim), no scripts and no
# application assets, since the static tree may be mid-refresh. They name no
# parish, so every deployment serves the same text. Their colours, corners,
# shadow and font come from the design tokens (#732), so each looks like a
# portal panel on the portal's page colour. They stay in the light scheme, as
# Family pages and email do. The font stack's double quotes become single
# ones, since they sit inside a double-quoted attribute.
_PAGE_STYLE = (
    f"margin:0;background:{COLORS['page']};color:{COLORS['ink']};"
    f"font:18px/1.5 {SANS.replace(chr(34), chr(39))}"
)
_CARD_STYLE = (
    "max-width:34rem;margin:12vh auto;padding:2rem 1.5rem;"
    f"background:{COLORS['paper']};border:1px solid {COLORS['border']};"
    f"border-radius:{RADII['radius']};box-shadow:{SHADOW['shadow']}"
)


def _caddy_page(*, title, heading, message, closing, refresh=False):
    """One panel page for Caddy to serve: a heading, a message and a muted line.

    ``refresh`` adds a one-minute automatic reload. Every argument is fixed
    HTML text from this module, never request data.
    """
    return "\n".join(
        (
            "<!doctype html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            *(('<meta http-equiv="refresh" content="60">',) if refresh else ()),
            f"<title>{title}</title>",
            "</head>",
            f'<body style="{_PAGE_STYLE}">',
            f'<main style="{_CARD_STYLE}">',
            f'<h1 style="margin:0 0 .75rem;font-size:1.5rem">{heading}</h1>',
            f'<p style="margin:0 0 .75rem">{message}</p>',
            f'<p style="margin:0;color:{COLORS["muted"]}">{closing}</p>',
            "</main>",
            "</body>",
            "</html>",
        )
    )


# Served when no web replica answers, above all during an upgrade, when web
# is stopped but Caddy keeps running (#162). It reloads itself after a
# minute. A failed update leaves it up, so it says whom to ask (#4081).
MAINTENANCE_PAGE = _caddy_page(
    title="Updating the site",
    heading="We&rsquo;re updating the site",
    message="Please try again in a couple of minutes. This page will reload by itself.",
    closing="If this lasts more than an hour, contact the parish office. "
    "Thank you for your patience.",
    refresh=True,
)

# Served when a request body is over Caddy's own limit (#2435). Since Caddy
# 2.11.8, request_body refuses an over-limit Content-Length at once with
# 413, before anything reads the body. Caddy's limits sit above the views'
# own, so this page answers only a body over Caddy's own limit;
# it names no route or limit, since the 6 MB default reaches it too. It does
# not reload: sending the same body again would fail the same way.
TOO_LARGE_PAGE = _caddy_page(
    title="Too large to send",
    heading="That is too large to send",
    message="What you sent is larger than this site accepts. "
    "Please go back, choose a smaller file, and try again.",
    closing="If you need help, contact the parish office.",
)

# Both pages: a strict policy (they have no scripts or remote assets) and no
# caching, so a browser never keeps either page once the site answers again.
# Never X-Frame-Options, which frame-ancestors covers: the Admin page script
# knows the application's own answers by it (ui-v1.js proxyAnswered, #4081).
_PAGE_HEADERS = (
    ("Content-Type", "text/html; charset=utf-8"),
    ("Cache-Control", "no-store"),
    (
        "Content-Security-Policy",
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)
# The maintenance page also tells clients when to come back.
_MAINTENANCE_HEADERS = (*_PAGE_HEADERS[:2], ("Retry-After", "120"), *_PAGE_HEADERS[2:])


def _error_block(statuses, *, page, headers, marker, status):
    """One ``handle_errors`` route: answer ``statuses`` with ``page`` as ``status``.

    The page goes in a Caddyfile heredoc named ``marker``, so it must hold no
    Caddy braces (which would be read as placeholders).
    """
    if "{" in page or "}" in page:
        raise ValueError("A Caddy error page must not contain Caddy braces.")
    lines = "\n".join(f'            {name} "{value}"' for name, value in headers)
    body = "\n".join("            " + line for line in page.split("\n"))
    return f"""    handle_errors {statuses} {{
        header {{
{lines}
        }}
        respond <<{marker}
{body}
            {marker} {status}
    }}
"""


def _error_blocks():
    """Caddy's error routes: the maintenance page and the too-large page.

    ``reverse_proxy`` raises a handler error only for its own upstream
    failures: 502 for a refused or failed dial, and also for a connection
    reset mid-request (a worker killed or out of memory); 503 when no upstream
    is available. Those all show the maintenance page, recorded as 503 in the
    access log. A response the application itself returns, including its own
    500s and 413s, passes straight through and never reaches
    ``handle_errors``, so neither page can hide a real application answer.
    Upstream timeouts (504) are deliberately left alone: a slow request is
    not an upgrade. A 413 here is Caddy's own ``request_body`` refusal
    (#2435), answered with the too-large page.
    """
    return _error_block(
        "502 503",
        page=MAINTENANCE_PAGE,
        headers=_MAINTENANCE_HEADERS,
        marker="MAINTENANCE",
        status=503,
    ) + _error_block(
        "413",
        page=TOO_LARGE_PAGE,
        headers=_PAGE_HEADERS,
        marker="TOOLARGE",
        status=413,
    )


# The three routes that admit a request body larger than 6 MB. Their old
# addresses are not kept (#864), so only the current ones admit it. Hosted
# files' upload (#346) takes one 10 MB file; Past campaigns' archive Review
# (#1018) one 20 MB workbook, whose view refuses an oversize Content-Length
# and an unauthorized request before it reads the body; Create the campaign's
# upload of last year's starting file (#527) one 28 MiB file, refused in the same way.
HOSTED_FILE_UPLOAD = "/admin/parish/files/uploads/"
ARCHIVE_REVIEW = "/admin/parish/past-campaigns/review/"
SETUP_FILE_UPLOAD = "/admin/campaign/first/file/uploads/"
LARGE_BODIES = f"{HOSTED_FILE_UPLOAD} {ARCHIVE_REVIEW} {SETUP_FILE_UPLOAD}"
# Caddy's limit on each of them sits one MiB above its view's own bound, in
# the same binary units (#2435): the hosted-file view's MAX_UPLOAD_REQUEST
# (11 MiB) and the archive Review's MAX_REVIEW_REQUEST (21 MiB). The starting
# file's (#527) sits almost one above its view's MAX_REQUEST: 28 MiB, the most that a
# site puts into the file, and room for the form around it. Since Caddy
# 2.11.8 refuses an over-limit Content-Length before anything reads the
# body, a limit at or below the view's would answer with Caddy's 413 where
# the view explains the limit; Caddy stays a backstop for a body over its own limit.
# A unit test holds each limit above its view's.
HOSTED_FILE_UPLOAD_LIMIT = "12MiB"
ARCHIVE_REVIEW_LIMIT = "22MiB"
SETUP_FILE_UPLOAD_LIMIT = "29MiB"
# Every body has BODY_READ_SECONDS to arrive, but the starting file's: beyond them its
# sender gets one second for each 200,000 bytes that arrived, so the largest file may
# take three minutes, at 1.6 Mbit/s. Caddy doesn't know who sends. That is acceptable:
# whoever sends less than this is cut off after the same 30 seconds, the time ends with
# the 29 MiB, and the view refuses a stranger before it reads the body, so no web thread
# waits for one.
# The server's own ``read_body`` caps every route, so a route's ``timeouts`` can only
# shorten it. That is why the server has what the largest file may take, and all other
# routes get their 30 seconds back from a ``timeouts`` of their own. Its second number,
# the bytes that earn a second more, is too large to matter; without it the 30 seconds
# would start again with every byte. A body that nobody reads, as after a 404, holds
# only an idle connection, for the server's limit at most. Caddy calls the handler
# experimental: the container test sends slow bodies on both kinds of route over
# HTTP/1.1, so a Caddy that changes it fails there.
BODY_READ_SECONDS, NO_EXTRA_TIME = 30, 1_000_000_000
SETUP_FILE_READ_RATE = 200_000
LONGEST_READ_SECONDS = 185
# Every other route. No view there accepts a body this large (the largest,
# the logo upload, holds its files to 5 MiB together), so nothing the
# application would explain is cut off; Django's own bound,
# DATA_UPLOAD_MAX_MEMORY_SIZE, is a plain 400 in any case.
ORDINARY_BODY_LIMIT = "6MB"
# A GET or HEAD has no use for a body: none of our pages or tools sends one, and a
# browser's ``fetch`` refuses to. A little is let through for an odd client.
READ_BODY_LIMIT = "8KB"
# Caddy receives a form whole before web sees the request (#4282), so web never
# waits for an ordinary form. The buffer is larger than the ordinary limit, so that no
# ordinary body fills it: Caddy reads on until the body's end, its limit or its
# time. Its memory grows with the bytes that arrive, to at most about twice their
# number, and is kept until the answer is passed on. The three larger routes get
# only their first part this way; their views check the token in the header, and the
# role, before they read the body.
REQUEST_BUFFER = "7MB"
# How long one piece of an answer (32 KiB of what web sends, 64 KiB of a static file)
# may wait for its reader. The time starts again with every piece, so a slow reader
# still gets everything within the server's ``write`` limit for the whole answer; it
# doesn't run while web is still preparing one. This is Caddy 2.11.9's own default,
# written down so that another Caddy keeps it. The container test shows it with
# shorter times.
STALLED_READER_SECONDS = 60


def render_caddy(configuration):
    """The Production Caddyfile: a public ACME site on the standard ports.

    See ``_caddyfile`` for the shared body. Production listens on both the
    HTTP and HTTPS ports (HTTP redirects to HTTPS) and obtains its certificate
    from Let's Encrypt.
    """
    return _caddyfile(
        configuration,
        site=production_hostname(configuration),
        global_options="    http_port 8080\n    https_port 8443",
        tls="""tls {
        issuer acme {
            dir https://acme-v02.api.letsencrypt.org/directory
        }
    }""",
    )


def render_local_caddy(configuration):
    """The LOCAL Caddyfile (#476): ``localhost`` under Caddy's own local CA.

    The site is served with ``tls internal``, so there is no ACME account and
    no public certificate; ``skip_install_trust`` keeps Caddy from trying to
    install that CA into the container's trust store (the developer's
    ``ca`` command exports it instead), and ``auto_https disable_redirects``
    leaves Caddy with no HTTP listener at all, so only the HTTPS port exists
    to be published. Everything else (the maintenance page, log filters, body
    limits and timeouts) is the production body unchanged. This renderer never
    consults ``production_hostname``; the only admitted profile is LOCAL.
    """
    if configuration.profile is not DeploymentProfile.LOCAL:
        raise ConfigError("The local ingress serves only the local profile.")
    if urlsplit(configuration.public_origin).hostname != "localhost":
        raise ConfigError("The local ingress serves only localhost.")
    return _caddyfile(
        configuration,
        site="localhost",
        global_options="\n".join(
            (
                "    https_port 8443",
                "    auto_https disable_redirects",
                "    skip_install_trust",
            )
        ),
        tls="tls internal",
    )


def render_ingress(configuration):
    """The Caddyfile for a proxied profile: production's or LOCAL's.

    The topology renderer calls this for every ``behind_proxy`` profile, so
    the choice of ingress lives here beside the two renderers.
    """
    if configuration.profile is DeploymentProfile.LOCAL:
        return render_local_caddy(configuration)
    return render_caddy(configuration)


def _caddyfile(configuration, *, site, global_options, tls):
    """Keep private data out of access and error logs, including upstream failures.

    Dropping the request object also handles encoded token paths without trying
    to enumerate every URL representation. Operational logs retain level, status,
    byte counts and duration; sensitive free-form errors become a fixed message.
    No active health checks remove the app when business readiness is unavailable.
    When no web replica answers (an upgrade stops web while Caddy keeps
    running), Caddy serves its own self-contained maintenance page instead.
    Static files keep fixed names (``ui-v1.js``), so they are sent with
    ``Cache-Control: no-cache``: browsers revalidate each use against the
    file server's ETag, and a mid-campaign fix reaches returning Families.
    A browser that accepts gzip gets the ``.gz`` copy that collect-static
    wrote beside a text file (#3095); ``precompressed`` only picks that file
    and sends its stored bytes, with ``Vary: Accept-Encoding`` and its own
    ETag, and never compresses or decompresses anything.
    Hosted files (#346): only their upload route admits a body over 6 MB,
    and Caddy buffers each served file, and each of the parish's images
    (``/branding/``, #4282), so a slow phone download never holds a web
    thread. Request bodies are buffered too, on every proxied route (see
    ``REQUEST_BUFFER``). Past campaigns (#1018): only the archive Review admits a
    larger one still. Both limits sit above their views' own (#2435; see
    ``HOSTED_FILE_UPLOAD_LIMIT``), and a body over any limit gets Caddy's
    too-large page.

    ``site`` is the site address, ``global_options`` the profile's lines of
    the global options block (ports, automatic HTTPS and trust, already
    indented), and ``tls`` the site's whole ``tls`` directive; the production
    and local renderers differ only there.

    The Security scan's ``.grype.yaml`` ignores Caddy image findings that
    this Caddyfile cannot reach (#2450, #2497): it relies on ``admin off``
    and on there being no ``encode``, ``tracing``, ``templates``,
    ``metrics`` or ``acme_server`` directive, and on ``precompressed``
    naming only ``gzip``. Adding a directive or a precompressed format means
    re-checking those entries; test_local_topology fails until then.

    ``precompressed gzip`` (#3095) is safe for those entries, though
    ``.grype.yaml`` does not name it: its Caddy module
    (``http.precompressed.gzip``) only names the ``.gz`` suffix, and
    ``file_server`` sends the stored bytes collect-static wrote, so no
    compression code runs, gzip or zstd, and nothing is decoded. A bare
    ``precompressed`` would mean ``br zstd gzip``, hence the explicit list.
    ``request_buffers`` and ``response_buffers`` (#4282) are options of
    ``reverse_proxy`` that copy bytes in memory; they reach none of the code
    those entries name.
    """
    budget = configuration.runtime_budget
    upstreams = " ".join(
        configuration.runtime_network.web(index) + ":8000"
        for index in range(budget.replicas)
    )
    transport = f"""            request_buffers {REQUEST_BUFFER}
            header_up -Forwarded
            header_up -X-Real-IP
            transport http {{
                dial_timeout 5s
                response_header_timeout {budget.proxy_timeout_seconds}s
                read_timeout {budget.proxy_timeout_seconds}s
                write_timeout {budget.proxy_timeout_seconds}s
            }}"""
    return f"""{{
    admin off
{global_options}
    log default {{
        output stdout
        format filter {{
            request delete
            resp_headers delete
            headers delete
            error delete
            msg replace proxy_event
            wrap json
        }}
    }}
    servers {{
        protocols h1 h2
        max_header_size 32KB
        timeouts {{
            read_header 10s
            read_body {LONGEST_READ_SECONDS}s
            write {budget.proxy_timeout_seconds}s
            write_idle {STALLED_READER_SECONDS}s
            idle 60s
        }}
    }}
}}

{site} {{
    {tls}
    log {{
        output stdout
        format filter {{
            request delete
            resp_headers delete
            headers delete
            error delete
            msg replace proxy_request
            wrap json
        }}
    }}
    route {{
        @internal path /health/* /metrics /metrics/*
        respond @internal 404
        @hosted_file_upload path {HOSTED_FILE_UPLOAD}
        request_body @hosted_file_upload {{
            max_size {HOSTED_FILE_UPLOAD_LIMIT}
        }}
        @archive_review path {ARCHIVE_REVIEW}
        request_body @archive_review {{
            max_size {ARCHIVE_REVIEW_LIMIT}
        }}
        @setup_file_upload path {SETUP_FILE_UPLOAD}
        request_body @setup_file_upload {{
            max_size {SETUP_FILE_UPLOAD_LIMIT}
        }}
        timeouts @setup_file_upload {{
            read_timeout {BODY_READ_SECONDS}s {SETUP_FILE_READ_RATE}
        }}
        @ordinary_time not path {SETUP_FILE_UPLOAD}
        timeouts @ordinary_time {{
            read_timeout {BODY_READ_SECONDS}s {NO_EXTRA_TIME}
        }}
        @ordinary_body not path {LARGE_BODIES}
        request_body @ordinary_body {{
            max_size {ORDINARY_BODY_LIMIT}
        }}
        @only_reads method GET HEAD
        request_body @only_reads {{
            max_size {READ_BODY_LIMIT}
        }}
        handle_path /static/* {{
            header Cache-Control "no-cache"
            root * /srv/static
            file_server {{
                precompressed gzip
            }}
        }}
        @hosted_file path /files/* /branding/*
        reverse_proxy @hosted_file {upstreams} {{
            response_buffers 11MB
{transport}
        }}
        reverse_proxy {upstreams} {{
{transport}
        }}
    }}
{_error_blocks()}}}
"""
