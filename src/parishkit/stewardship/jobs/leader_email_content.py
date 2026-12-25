"""The fixed content of a Ministry leader email (#1592).

One email tells one Ministry leader user that they can sign in to the Admin
portal, with which address and Google Account, and how many requests are
open in each Ministry they lead (admin-portal specification, "Email Ministry
leaders"). Before the campaign opens it says when it opens instead
(``opening_date``, #3891). It is compiled once, by the preparation Task,
from the facts its request's database guard recorded; the recipient row keeps
the result, and every attempt sends exactly that.

The wording is fixed: Pages and emails does not edit it. It names no
parishioner and carries no contact or request detail (email is not an
audited channel). The Google Account guidance is the shared wording of
``accounts.google_account_help`` (#1593), never restated here. Ministry names
are ParishSoft's, repaired for display as everywhere else
(``ministry_display_name``). The markup is the Admin report emails' closed
set (``web.report_markup``), so the private mail helper's weekly-report
validator admits it unchanged.
"""

from dataclasses import dataclass
from types import MappingProxyType

from parishkit.stewardship.accounts.google_account_help import (
    STILL_STUCK,
    WHICH_ADDRESS,
)
from parishkit.stewardship.reports.links import report_url
from parishkit.stewardship.source.catalog_names import ministry_display_name
from parishkit.stewardship.web.content import text_html
from parishkit.stewardship.web.dates import format_date, normalized
from parishkit.stewardship.web.design_tokens import current_palette
from parishkit.stewardship.web.report_markup import STYLES, button, styles

# The Admin portal pages the email links: its sign-in page and the Ministry
# requests page (admin-portal specification, "Address map").
SIGN_IN_PATH = "/admin/login"
REQUESTS_PATH = "/admin/reports/ministries/"
# The states of a campaign that hasn't opened to Families yet.
BEFORE_OPENING = frozenset({"draft", "scheduled"})
# Room for the "[TEST] " prefix within the 254-character subject limit.
MAX_SUBJECT = 247


@dataclass(frozen=True)
class LeaderMinistry:
    """One led Ministry and its open requests, as the request recorded them."""

    duid: int
    name: str
    join: int
    leave: int

    @classmethod
    def from_fact(cls, value):
        """Read one recorded Ministry, refusing anything but its closed shape."""
        if (
            type(value) is not dict
            or set(value) != {"duid", "name", "join", "leave"}
            or any(type(value[key]) is not int for key in ("duid", "join", "leave"))
            or not isinstance(value["name"], str | None)
            or value["join"] < 0
            or value["leave"] < 0
        ):
            raise ValueError("Invalid Ministry leader email fact.")
        return cls(
            value["duid"],
            ministry_display_name(value["duid"], value["name"]),
            value["join"],
            value["leave"],
        )


@dataclass(frozen=True)
class LeaderEmailFacts:
    """Everything one request's emails say, apart from each leader's address.

    ``ministries`` maps each leader address to its Ministries in the order
    the request recorded them. ``testing_recipient`` is set exactly in
    Testing, where every email goes to it instead. ``opens_on`` is the date the
    campaign opens, in the parish's date form, exactly while it hasn't opened.
    """

    parish: str
    campaign: str
    public_origin: str
    mode: str
    testing_recipient: str | None
    ministries: MappingProxyType
    opens_on: str | None = None

    def __post_init__(self):
        """Refuse a mode and Testing recipient that disagree."""
        if self.mode not in ("testing", "production") or (
            self.testing_recipient is None
        ) != (self.mode == "production"):
            raise ValueError("Invalid Ministry leader email routing.")


def recorded_ministries(recipients):
    """Each address's Ministries from a request's recorded ``recipients``."""
    if type(recipients) is not list:
        raise ValueError("Invalid Ministry leader email facts.")
    result = {}
    for item in recipients:
        if (
            type(item) is not dict
            or set(item) != {"email", "ministries"}
            or type(item["email"]) is not str
            or type(item["ministries"]) is not list
            or item["email"] in result
        ):
            raise ValueError("Invalid Ministry leader email facts.")
        result[item["email"]] = tuple(
            LeaderMinistry.from_fact(value) for value in item["ministries"]
        )
    return MappingProxyType(result)


def opening_date(state, configuration):
    """The day the campaign opens while it hasn't opened yet, else None.

    ``state`` is the campaign's lifecycle state, never judged from a clock;
    ``configuration`` is its ``CampaignConfiguration``.
    """
    return configuration.start_date if state in BEFORE_OPENING else None


def opens_on(opening, parish):
    """An ``opening_date`` in ``parish``'s date form, or None without one."""
    return (
        None
        if opening is None
        else format_date(opening, normalized(parish.date_format))
    )


def nothing_waits(ministries):
    """Whether none of a leader's Ministries has a request To review.

    Before the campaign opens only a Testing rehearsal's practice requests can
    wait; a leader who has some is told their counts, as after the opening.
    """
    return not any(item.join or item.leave for item in ministries)


def counts_text(ministry):
    """A Ministry's requests to join and to leave still To review, in plain
    words: the stage the count adds up, never "open" (#2331)."""
    if not (ministry.join or ministry.leave):
        return "None to review"
    return f"{ministry.join} asking to join · {ministry.leave} asking to leave"


def portal_urls(public_origin):
    """The sign-in and Ministry requests links on the deployment's public origin.

    ``report_url`` validates the origin (an HTTP origin with no credentials,
    path, query or fragment), so both links share its checks.
    """
    requests = report_url(public_origin, REQUESTS_PATH)
    return requests[: -len(REQUESTS_PATH)] + SIGN_IN_PATH, requests


def _link(url, label):
    """One link in the report emails' closed markup."""
    return (
        f'<a href="{text_html(url)}" style="{styles(current_palette())["link"]}" '
        f'rel="noopener noreferrer">{text_html(label)}</a>'
    )


def _paragraph(value):
    """One plain-text paragraph as escaped HTML."""
    return f"<p>{text_html(value)}</p>"


def _heading(value):
    """One section heading, styled as the report emails' headings."""
    return f'<h2 style="{STYLES["heading"]}">{text_html(value)}</h2>'


def _ministries_part(facts, ministries):
    """What the email says of the leader's Ministries.

    ``(intro, heading, paragraphs, items)``: the email's first paragraph, then
    the section's heading, its paragraphs and one ``(name, words after it)``
    per Ministry. Before the campaign opens, with nothing to review, the
    section says when it opens and that no email follows (#3891).
    """
    if facts.opens_on is not None and nothing_waits(ministries):
        return (
            f"You can now sign in to the {facts.parish} stewardship portal as a "
            "Ministry leader. Once the stewardship campaign "
            f"“{facts.campaign}” opens, you can see there the requests "
            "parishioners make to join or leave the Ministries you lead, and "
            "follow them up.",
            "When the campaign opens",
            (
                f"The campaign opens on {facts.opens_on}. There is nothing to "
                "review yet: requests appear once Families answer.",
                "The portal sends no email when a request arrives, so sign in "
                "now and then to look.",
                "The Ministries you lead:",
            ),
            [(item.name, "") for item in ministries],
        )
    return (
        f"You can now sign in to the {facts.parish} stewardship portal as a "
        "Ministry leader. There you can see the requests parishioners made in "
        f"the stewardship campaign “{facts.campaign}” to join or leave the "
        "Ministries you lead, and follow them up.",
        "Waiting in your Ministries",
        (
            "Requests from Families to join or leave your Ministries that are "
            "still To review in the current campaign:",
        ),
        [(item.name, f": {counts_text(item)}") for item in ministries],
    )


def render_leader_email(facts, address):
    """Compile one leader's email: ``(subject, html, text, routed)``.

    ``routed`` is the one address the envelope holds: the leader's own in
    Production, the Testing recipient in Testing, where the subject and
    both bodies also say who the email was meant for, as the Administrator
    digests do (background-processing specification, "Mode routing").
    """
    if not isinstance(facts, LeaderEmailFacts) or address not in facts.ministries:
        raise ValueError("Unknown Ministry leader email recipient.")
    ministries = facts.ministries[address]
    sign_in, requests = portal_urls(facts.public_origin)
    subject = (
        f"Sign in to see your Ministry requests — {' '.join(facts.parish.split())}"
    )
    if len(subject) > MAX_SUBJECT:
        subject = subject[: MAX_SUBJECT - 1].rstrip() + "…"
    intro, heading, paragraphs, items = _ministries_part(facts, ministries)
    address_line = f"Your sign-in address is {address}, the address this email went to."
    html = [
        "<p>Hello,</p>",
        _paragraph(intro),
        button(sign_in, "Sign in"),
        _heading("How to sign in"),
        _paragraph(address_line),
        _paragraph(str(WHICH_ADDRESS)),
        _heading(heading),
        *(_paragraph(line) for line in paragraphs),
        "<ul>"
        + "".join(
            f"<li><strong>{text_html(name)}</strong>{text_html(words)}</li>"
            for name, words in items
        )
        + "</ul>",
        f"<p>{_link(requests, 'Open Ministry requests')}</p>",
        _paragraph(str(STILL_STUCK)),
    ]
    text = [
        "Hello,",
        intro,
        f"Sign in: {sign_in}",
        "How to sign in",
        address_line,
        str(WHICH_ADDRESS),
        heading,
        *paragraphs[:-1],
        paragraphs[-1] + "".join(f"\n- {name}{words}" for name, words in items),
        f"Open Ministry requests: {requests}",
        str(STILL_STUCK),
    ]
    routed = address
    if facts.mode == "testing":
        routed = facts.testing_recipient
        description = f"TEST — sent to {routed} instead of Ministry leader {address}."
        subject = "[TEST] " + subject
        html = ["<h2>TEST</h2>", _paragraph(description), *html]
        text = [description, *text]
    return subject, "".join(html), "\n\n".join(text), routed
