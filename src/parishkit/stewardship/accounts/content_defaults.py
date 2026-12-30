"""Approved default text for every named Family page and email template slot.

These defaults are parish-neutral: every parish fact comes from a placeholder
that is filled in from the configured Parish profile, campaign and mail
settings. They are only a starting point. The setup wizard can copy them into
empty slots in one step, and each editor can start an empty slot from its
default. Either way the text goes through the same ``ContentForm`` validation
and sanitization as text an Admin types, so a default can never bypass a
content rule.

Every email has an HTML body. Its plain-text alternative is derived from that
HTML; the shared extraction writes each link as "label: URL", which keeps the
required ``{{ family_url }}`` in both alternatives of invitations and
reminders.
"""

from dataclasses import dataclass

from parishkit.stewardship.web.content import prepare_content

# Contact sentence shared by several pages; kept identical on purpose.
_CONTACT = "the parish office at {{ parish_phone }} or email {{ parish_email }}"
# The Family form works in portrait on phones, so the help line gives no
# orientation advice.
_HELP = (
    "<p>If you need help, or your link isn’t working, contact the parish "
    "office at {{ parish_phone }} or {{ parish_email }}.</p>"
)
# What stands right after the button of the invitation and the reminder. The
# address is a real link, since not every mail program makes one of a bare
# address (#4071).
_ALTERNATE_ACCESS = (
    "<p>If the button above doesn’t work, go to "
    '<a href="{{ generic_family_url }}">{{ generic_family_url }}</a> and enter '
    "your household’s code: <strong>{{ family_code }}</strong></p>"
    "<p>This link and code are for your household only, so please don’t forward "
    "this email.</p>"
)
_SIGNATURE = "<p>In gratitude,<br>The Stewardship Team</p>"

# The confirmation email's online-giving sentence. Placeholders have no
# conditionals, and a campaign without the Financial module has no pledge, so
# the default invites online giving without assuming one (#385).
_GIVE_ONLINE = (
    "If you would like to give online through {{ parish_name }}’s online "
    'giving service, <a href="{{ online_giving_url }}">please click here</a>.'
)
# The earlier sentence, which always mentioned a pledge. See RETIRED_EMAILS.
_GIVE_ONLINE_PLEDGE = (
    "If you chose to use {{ parish_name }}’s online service to fulfill your "
    '{{ campaign_year }} pledge, <a href="{{ online_giving_url }}">please click '
    "here</a>."
)


# The confirmation email's last paragraph: how to change an answer, until when
# and whom to ask (#4071). The email holds neither the link nor the code, so it
# points to the invitation. "By", since the form is open on the last day too.
_CHANGE_AN_ANSWER = (
    "To change an answer, open the link in your invitation email again by "
    "{{ campaign_end }} and submit again. Your latest answers count. If you "
    f"need help, contact {_CONTACT}."
)
# The earlier paragraph, frozen. See RETIRED_EMAILS.
_CHANGE_BY_CONTACT = f"If anything needs to change, please contact {_CONTACT}."


def _confirmation(give_online, change):
    """The submission confirmation email with one online-giving sentence and
    one last paragraph on changing an answer.

    ``{{ online_giving_url }}`` falls back to the parish website when no giving
    page is configured, so the link always has a real target.
    """
    return DefaultEmail(
        "Thank you: your {{ parish_name }} stewardship renewal was received",
        "<p>Thank you for completing {{ parish_name }}’s {{ campaign_name }} for "
        "the {{ family_name }} household. This email confirms that we received "
        "your submission.</p>"
        "<p>On behalf of the Stewardship Team, we appreciate your commitment to "
        "<strong>devote time</strong> to worship and prayer, <strong>share your "
        "talents</strong>, <strong>give your treasure</strong>, and <strong>protect "
        f"the earth</strong>. {give_online}</p>"
        "<p>Thank you for your continued support of our community!</p>"
        "<p>Peace in Christ,<br>The Stewardship Team</p>"
        # Formerly the separate receipt closing note (#260), still last.
        f"<p>{change}</p>",
    )


# The Ministry text before #3090, frozen (see RETIRED_PAGES). A campaign that
# saved it untouched still shows it, and so does one that saved the text
# before #2998 (see REDRAWN_AS).
_MINISTRY_BEFORE_3090 = (
    "<p>Every talent is a gift from God. If this person’s ministries below "
    "are right, choose <strong>All correct</strong>. To stop one or to join "
    "another, choose <strong>Change details</strong>; someone from a ministry "
    "you join will contact you.</p>"
)


# The Welcome and Financial texts before #3091, frozen (see RETIRED_PAGES).
# A campaign that saved one untouched still shows it (see REDRAWN_PAGES).
_WELCOME_BEFORE_3091 = (
    "<h2>Welcome to {{ parish_name }}’s {{ campaign_year }} stewardship "
    "renewal</h2>"
    "<p>Time is a limited resource. People often say that they “don’t have "
    "enough time” – but God gives us all the time we need. We must ask "
    "ourselves: “How do I choose to use my time?” Are <strong>worship"
    "</strong> and <strong>prayer</strong> part of my priorities? Please "
    "consider these opportunities and commit to them in {{ campaign_year }}:</p>"
    "<h3>Worship</h3>"
    "<ul><li>Receive the Eucharist</li>"
    "<li>Attend Mass on Sundays</li>"
    "<li>Attend Mass on Holy Days</li>"
    "<li>Watch Mass by livestream if you are homebound</li>"
    "<li>Attend daily Mass</li>"
    "<li>Go to Reconciliation</li></ul>"
    "<h3>Personal prayer</h3>"
    "<ul><li>Spend time in personal prayer</li>"
    "<li>Say grace before meals</li>"
    "<li>Study Scripture (read the Bible)</li>"
    "<li>Attend Eucharistic Adoration</li>"
    "<li>Pray the Rosary</li>"
    "<li>Pray for vocations</li>"
    "<li>Pray the Stations of the Cross</li>"
    "<li>Walk a labyrinth</li></ul>"
    "<h3>Group prayer</h3>"
    "<ul><li>Participate in a Bible study</li>"
    "<li>Pray with loved ones</li>"
    "<li>Organize or join a small prayer group</li></ul>"
)
_FINANCIAL_BEFORE_3091 = (
    "<p>Treasure is the word most often associated with stewardship. Many "
    "reduce this beautiful spirituality to a “nice way to ask for money” when "
    "it is much more. Stewardship encompasses sharing all of our blessings, "
    "so our finances are included. It is not so much the gift, but our "
    "intention to give, that is important.</p>"
    "<p>Your stewardship contributions support the ministries, programs, "
    "staff, and other operating expenses of {{ parish_name }}. Making an "
    "annual commitment helps the parish plan its budget.</p>"
    "<ul><li>If you did not make a pledge last year, please consider doing so "
    "this year. A pledge is made in good faith and may be increased or "
    "decreased if your circumstances change.</li>"
    "<li>If you give cash in the collection, please consider envelopes or "
    "online giving so we can record your gifts.</li>"
    "<li>If you already give regularly, thank you! If you are able, please "
    "consider increasing your pledge by 1%, 3%, or 5%.</li></ul>"
    "<p><strong>Other ways to give:</strong> ask your employer about matching "
    "gifts. If you are 70½ or older, ask your tax advisor about a Qualified "
    "Charitable Distribution from your IRA directly to {{ parish_name }}.</p>"
    "<p><strong>Please note:</strong> the commitment you make here covers "
    "{{ financial_start }} through {{ financial_end }}.</p>"
    "<p>Thank you for your generosity!</p>"
)


# The access-denied text before #4383, which named only an invitation email,
# frozen (see RETIRED_PAGES). A campaign that saved it untouched still shows
# it, and so does one that saved the text before #3089 (see REDRAWN_AS).
_ACCESS_DENIED_BEFORE_4383 = (
    "<p>We couldn’t open your household’s renewal with that code or link. "
    "Please check that you entered the Family code exactly as it appears in "
    "your invitation email, or use the personal link in that email.</p>"
    "<p>If you still can’t get in, contact the parish office at "
    "{{ parish_phone }} or email {{ parish_email }}, and we’ll help.</p>"
)


PAGES = {
    # Short (#3091), with no heading of its own: the page shows its Welcome
    # heading, and its header already names the parish and the campaign.
    "welcome": (
        "<p>Time is a limited resource, but God gives us all the time we need. "
        "How do we choose to use it? Please consider making <strong>worship"
        "</strong> and <strong>prayer</strong> part of your priorities in "
        "{{ campaign_year }}:</p>"
        "<ul><li>Attend Mass on Sundays and Holy Days, or watch by livestream if "
        "you are homebound</li>"
        "<li>Receive the Eucharist and go to Reconciliation</li>"
        "<li>Spend time in personal prayer and read Scripture</li>"
        "<li>Attend daily Mass or Eucharistic Adoration, or pray the Rosary</li>"
        "<li>Pray with loved ones, or join a Bible study or prayer group</li></ul>"
    ),
    # Kept to one sentence: the sign-in page is only the code entry. Contact
    # details are on the access-denied page instead. Where the code is, the
    # page's fixed "Can't find your code?" line already says (#3089), so this
    # does not repeat it.
    "login_help": "<p>Enter your Family code to open your household’s form.</p>",
    # A Family without email gets a letter, perhaps before the opening (#4383).
    "pre_start": (
        "<p>{{ parish_name }}’s {{ campaign_year }} stewardship renewal opens on "
        "{{ campaign_start }}. Your household’s invitation comes by email or by "
        "letter. Once the renewal is open, the Family code in it opens your "
        "form.</p>"
        f"<p>Questions? Contact {_CONTACT}.</p>"
    ),
    "post_end": (
        "<p>{{ parish_name }}’s {{ campaign_year }} stewardship renewal closed on "
        "{{ campaign_end }}. Thank you to every household that took part.</p>"
        "<p>If you still need to update your ministry involvement or financial "
        f"commitment, please contact {_CONTACT}.</p>"
    ),
    "census": (
        "<p>Please check your household’s information below for accuracy and "
        "correct anything that has changed. The parish office does its best to "
        "keep this information up to date, so please understand if you see "
        "errors.</p>"
    ),
    # Kept to one sentence: on a phone every line pushes the first field down.
    "member_census": (
        "<p>Please check this person’s information and correct anything that "
        "has changed.</p>"
    ),
    # Short for phones (#292); drawn just above the first Member's Ministry
    # participation card (#2680, #2998). The bold labels match the Ministry
    # card's answers exactly (static family-v1.js): All correct and Change
    # details, the census card's, for a person in a Ministry, and Join a
    # ministry and Not now for one in none (#3090), whom the first card may
    # be about. Leaving is always honored. The opening sentence is kept from
    # the earlier defaults (Administrator, 2026-12-18).
    "ministry": (
        "<p>Every talent is a gift from God. "
        "Check each person’s ministries below. If they’re right, choose "
        "<strong>All correct</strong>; to stop one or add another, choose "
        "<strong>Change details</strong>. For someone not in a ministry yet, "
        "choose <strong>Join a ministry</strong> or <strong>Not now</strong>. "
        "Someone from each ministry you join will contact you.</p>"
    ),
    # Shorter (#3091). It names no commitment period: the pledge panel's
    # "This pledge is for the stewardship period of …" sentence states it
    # (parishioner-portal spec, "Financial stewardship").
    "financial": (
        "<p>Treasure is the word most often associated with stewardship, but "
        "stewardship means sharing all of our blessings, our finances included. "
        "It is not so much the gift as our intention to give that matters.</p>"
        "<p>Your contributions support the ministries, programs, staff, and "
        "other operating expenses of {{ parish_name }}, and an annual commitment "
        "helps the parish plan its budget. A pledge is made in good faith and "
        "may be increased or decreased if your circumstances change.</p>"
        "<ul><li>No pledge last year? Please consider making one this year.</li>"
        "<li>Giving cash in the collection? Please consider envelopes or online "
        "giving so we can record your gifts.</li>"
        "<li>Already giving regularly? Thank you! If you are able, please "
        "consider increasing your pledge by 1%, 3%, or 5%.</li></ul>"
        "<p><strong>Other ways to give:</strong> employer matching gifts and, "
        "if you are 70½ or older, a Qualified Charitable Distribution from your "
        "IRA directly to the parish (ask your tax advisor).</p>"
        "<p>Thank you for your generosity!</p>"
    ),
    # Optional page between Financial and Additional information. Removing
    # this content (or leaving it empty) removes the page from the Family form.
    "closing": (
        "<h2>Protect the earth</h2>"
        "<p>The Church’s teaching on stewardship of the earth sees its goods as "
        "gifts from God, intended for the benefit of everyone. We are called to "
        "<strong>protect</strong> these gifts as stewards and trustees, not as "
        "mere consumers and users. Please consider:</p>"
        "<h3>At home and at work</h3>"
        "<ul><li>Avoid printing emails and making photocopies</li>"
        "<li>Reduce your use of electricity; turn off lights in rooms you are not "
        "using</li>"
        "<li>Reduce water use</li>"
        "<li>Recycle what you can</li>"
        "<li>Set your thermostat a little higher in summer and lower in winter</li>"
        "<li>Wash and dry full loads, and use the right water level on your "
        "washer</li>"
        "<li>Caulk and weather-strip doors and windows</li></ul>"
        "<h3>In your yard</h3>"
        "<ul><li>Leave grass clippings on the lawn</li>"
        "<li>Water early or late in the day</li></ul>"
        "<h3>On the road</h3>"
        "<ul><li>Walk, carpool, or take public transportation</li>"
        "<li>Check tire pressure and keep your car well maintained</li></ul>"
    ),
    "additional": (
        "<p>If you have any additional information that you wish to share with "
        "{{ parish_name }} that was not covered by any previous question, please "
        "enter it here.</p>"
    ),
    "review": (
        "<p>Please review your household’s answers below. You can go back to any "
        "section to make changes.</p>"
    ),
    # The page's own "Thank you!" heading and its success notice come before
    # this text (#3092), so it repeats neither. It promises no confirmation
    # email, which not every Family gets; a parish may add that (#4165).
    "thank_you": (
        "<p>Thank you for taking the time to complete {{ parish_name }}’s "
        "electronic stewardship renewal. We appreciate your reflection in "
        "completing this for your household.</p>"
    ),
    "access_denied": (
        "<p>We couldn’t open your household’s renewal with that code or link. "
        "Please check that you entered the Family code exactly as it appears in "
        "your invitation. If your invitation is an email, you can also use the "
        "personal link in it.</p>"
        "<p>If you still can’t get in, contact the parish office at "
        "{{ parish_phone }} or email {{ parish_email }}, and we’ll help.</p>"
    ),
}


@dataclass(frozen=True)
class DefaultEmail:
    """One default email: a one-line subject and its HTML body."""

    subject: str
    html: str


_INVITATION_SUBJECT = "{{ parish_name }} {{ campaign_year }} Stewardship Renewal"
_BEGIN = (
    '<p><strong><a href="{{ family_url }}">Begin your household’s renewal'
    "</a></strong></p>"
)
# The invitation's letter, the same words before and after #4071.
_INVITATION_LETTER = (
    "<p>Stewardship is acknowledging God as Creator and Giver of all gifts "
    "and living each day in gratitude and with generosity of those gifts. It "
    "is making God’s love visible by imitating Jesus. We do this when we "
    "spend time in worship and prayer, use our talents to serve our parish, "
    "share our treasure, and protect our earth.</p>"
    "<p>Welcome to {{ parish_name }}’s <strong>online</strong> Stewardship "
    "Renewal for {{ campaign_year }}. Will you help us by making stewardship "
    "a way of life?</p>"
    "<p>Even if you already attend Mass, give, and serve in ministries, please "
    "make a {{ campaign_year }} commitment. A stewardship commitment is a "
    "voluntary, annual promise, between you and God, to support our parish’s "
    "mission. It turns giving from an afterthought into an intentional act of "
    "faith, and it helps the parish plan its budget, ministries, and "
    "outreach. Commitments can be adjusted if your circumstances change.</p>"
    "<p>Please look for <strong>new</strong> ministries. They offer new ways "
    "to serve our community.</p>"
    "<p><em>Even if you choose to keep everything the same as last year, "
    "please submit your renewal so we can keep our parish records "
    # Placeholders have no conditionals, and {{ financial_start }} is empty
    # for a campaign without a financial period, so this names the
    # campaign year, which always has a value.
    "accurate.</em> The commitment you make is for {{ campaign_year }}.</p>"
)


def _reminder(alternate_access):
    """The reminder email with one paragraph (or two) after its button."""
    return DefaultEmail(
        "Reminder: {{ parish_name }} {{ campaign_year }} Stewardship Renewal",
        "<p>Dear {{ head_salutation }}:</p>"
        "<p><strong>Reminder!</strong> We have not yet received your household’s "
        "{{ campaign_year }} Stewardship Renewal. After {{ campaign_end }}, the "
        "online renewal will no longer be available. Please help us by "
        "committing to stewardship as a way of life!</p>"
        '<p><strong><a href="{{ family_url }}">Complete your household’s '
        "{{ campaign_year }} renewal"
        "</a></strong></p>" + alternate_access + "<p><strong>On behalf of the "
        "Stewardship Team, thank you in advance for completing your "
        "{{ campaign_year }} {{ parish_name }} Stewardship Renewal!</strong></p>"
        + _SIGNATURE
        + _HELP,
    )


EMAILS = {
    # What is asked, by when, and the button come before the letter (#4071): a
    # phone shows them without scrolling, and an inbox shows the first words.
    "initial": DefaultEmail(
        _INVITATION_SUBJECT,
        "<p>Dear {{ head_salutation }}:</p>"
        "<p>Please complete your household’s renewal by {{ campaign_end }}.</p>"
        + _BEGIN
        + _ALTERNATE_ACCESS
        + _INVITATION_LETTER
        + _SIGNATURE
        + _HELP,
    ),
    "reminder": _reminder(_ALTERNATE_ACCESS),
    "confirmation": _confirmation(_GIVE_ONLINE, _CHANGE_AN_ANSWER),
    "daily_digest": DefaultEmail(
        # The compiled report adds the report day and parish (#720):
        # "Annual campaign — daily report, November 2, 2026 (Example Parish)".
        "{{ campaign_name }} — daily report",
        # No intro (#1532): the compiled report opens with "Here is
        # yesterday’s report; all data is as of …", so a default intro would
        # say it twice. An Administrator may still write one.
        "",
    ),
    "weekly_digest": DefaultEmail(
        "{{ campaign_name }} — weekly report",
        "<p>Here are this week’s requests for follow-up.</p>",
    ),
}


# Earlier defaults that content may still hold unmodified. Changing a default
# only changes content created or reset afterwards; a parish's saved content
# keeps its text. matches_default() accepts these too, so a slot saved from an
# earlier default still shows as the default rather than as customized.
# The report intros before #720, which repeated the parish and campaign the
# subject now names and called the previous day "today".
_OLD_DAILY_HTML = (
    "<p>Here is today’s progress report for {{ parish_name }}’s "
    "{{ campaign_name }} ({{ campaign_start }} – {{ campaign_end }}). The "
    "figures below count only submitted Family responses; Testing responses "
    "are never included. Open the protected report for full details.</p>"
)
_OLD_WEEKLY_HTML = (
    "<p>Here is this week’s summary for {{ parish_name }}’s "
    "{{ campaign_name }}. The figures below count only submitted Family "
    "responses. Use the link to open the protected report with full "
    "details.</p>"
)


def _older_salutation(email):
    """The same email greeting the heads by the placeholder's older name (#471)."""
    return DefaultEmail(
        email.subject,
        email.html.replace("{{ head_salutation }}", "{{ family_member_names }}"),
    )


# The invitation, reminder and confirmation before #4071, frozen. Every
# campaign stores its own copy of each email and sends that copy, so one that
# exists keeps these words, edited or not (Administrator, 2026-12-27).
_ALTERNATE_ACCESS_BEFORE_4071 = (
    "<p>If the link above doesn’t work, go to {{ generic_family_url }} and enter "
    "your household’s code: <strong>{{ family_code }}</strong></p>"
)
_INVITATION_BEFORE_4071 = DefaultEmail(
    _INVITATION_SUBJECT,
    "<p>Dear {{ head_salutation }}:</p>"
    + _INVITATION_LETTER
    + _BEGIN
    + _ALTERNATE_ACCESS_BEFORE_4071
    + _SIGNATURE
    + _HELP,
)
_REMINDER_BEFORE_4071 = _reminder(_ALTERNATE_ACCESS_BEFORE_4071)


# Earlier page defaults, so a page saved untouched from one still counts as
# the default (matches_default).
#
# Frozen value: each entry must stay exactly the text that was once shipped
# (test_the_retired_welcome_default_is_frozen and its neighbours pin their
# digests).
RETIRED_PAGES = {
    # The Welcome text before #385, whose heading had a straight apostrophe,
    # and the one before #3091.
    "welcome": (
        _WELCOME_BEFORE_3091.replace("{{ parish_name }}’s", "{{ parish_name }}'s", 1),
        _WELCOME_BEFORE_3091,
    ),
    # The Financial text before #3091, which repeated the pledge's period.
    "financial": (_FINANCIAL_BEFORE_3091,),
    # The Ministry text before the Ministry card (#2998), which named the
    # choices the card now keeps behind Change details, and the one before
    # #3090, which named only the answers of a person in a Ministry.
    "ministry": (
        "<p>Every talent is a gift from God. For each ministry, keep "
        "<strong>Continue in this ministry</strong>, or choose <strong>Stop "
        "participating in this ministry</strong>. "
        "To join or learn about another, tap or click <strong>here to join more "
        "ministries</strong>; someone from that ministry will contact you.</p>",
        _MINISTRY_BEFORE_3090,
    ),
    # The access-denied text before #3089, which read "the <parish name>
    # parish office" ("the Sample Parish parish office"), and the one before
    # #4383, which named only an invitation email.
    "access_denied": (
        "<p>We couldn’t open your household’s renewal with that code or link. "
        "Please check that you entered the Family code exactly as it appears in "
        "your invitation email, or use the personal link in that email.</p>"
        "<p>If you still can’t get in, contact the {{ parish_name }} parish "
        "office at {{ parish_phone }} or email {{ parish_email }}, and we’ll "
        "help.</p>",
        _ACCESS_DENIED_BEFORE_4383,
    ),
    # The text before #4383, which promised every Family an email.
    "pre_start": (
        "<p>{{ parish_name }}’s {{ campaign_year }} stewardship renewal opens on "
        "{{ campaign_start }}. Your household will receive an email invitation "
        "with a personal link when it opens.</p>"
        "<p>Questions? Contact the parish office at {{ parish_phone }} or email "
        "{{ parish_email }}.</p>",
    ),
    # The sign-in instructions before #3089, which said a third time that the
    # code is in the invitation email.
    "login_help": (
        "<p>Enter the Family code from your invitation email, or use the personal "
        "link in that email.</p>",
    ),
    # The Thank You text before #3092, which repeated the page's "Thank
    # you!" heading, told the Family they could close a page that had
    # already signed them out, and always promised a confirmation email.
    "thank_you": (
        "<p>Thank you for taking the time to complete {{ parish_name }}’s "
        "electronic stewardship renewal. We appreciate your reflection in "
        "completing this for your household.</p>"
        "<h2>Thank You!</h2>"
        "<p>(You may now close this page.)</p>"
        "<p>Within a few minutes, you will receive an email confirming the "
        "successful submission of your renewal (please check your spam "
        "folder!).</p>",
    ),
}


# Frozen values, as RETIRED_PAGES: test_the_retired_family_emails_are_frozen
# pins their digests, so a change to a part they share with today's emails
# fails there. Give the retired email its own copy of the part then.
RETIRED_EMAILS = {
    # Before #471 (the placeholder's older name), and before #4071.
    "initial": (_older_salutation(_INVITATION_BEFORE_4071), _INVITATION_BEFORE_4071),
    "reminder": (_older_salutation(_REMINDER_BEFORE_4071), _REMINDER_BEFORE_4071),
    # Before #385, whose giving sentence mentioned a pledge, and before #4071.
    "confirmation": (
        _confirmation(_GIVE_ONLINE_PLEDGE, _CHANGE_BY_CONTACT),
        _confirmation(_GIVE_ONLINE, _CHANGE_BY_CONTACT),
    ),
    # The report defaults before #720 (subjects and intros), the intro
    # before #1016, which also said Testing responses are never included,
    # and the intro before #1532, which the compiled opening line replaced.
    "daily_digest": (
        DefaultEmail(
            "{{ campaign_name }} — daily report", "<p>Here is yesterday’s report.</p>"
        ),
        DefaultEmail(
            "{{ campaign_name }} — daily report",
            "<p>Here is yesterday’s report. Testing responses are never included.</p>",
        ),
        DefaultEmail("{{ campaign_name }}: daily progress report", _OLD_DAILY_HTML),
        DefaultEmail("{{ campaign_name }} — daily report", _OLD_DAILY_HTML),
    ),
    "weekly_digest": (
        DefaultEmail("{{ campaign_name }}: weekly summary", _OLD_WEEKLY_HTML),
        DefaultEmail("{{ campaign_name }} — weekly report", _OLD_WEEKLY_HTML),
    ),
}


def email_text(html):
    """Plain-text alternative that keeps each link's target visible.

    The shared extraction already writes every link as "label: target".
    """
    return prepare_content(html).text


# Pages whose untouched earlier default is drawn as today's default (#2998).
# Every campaign stores its own copy of each default page, which keeps its
# words when a default improves, so an improvement would otherwise reach
# only campaigns created afterwards, never a running one.
# A page is redrawn when its untouched earlier default contradicts or
# repeats what the form now shows. The earlier Ministry text names
# Family-form controls the Ministry card now keeps behind Change details,
# so a copy still holding it would send Families looking for controls they
# cannot see. The earlier access-denied text said "the <parish name> parish
# office" ("the Sample Parish parish office"), and the earlier sign-in
# instructions repeated the sign-in page's fixed "Can't find your code?"
# line (#3089). A parish's own words are never redrawn: any edit, however
# small, keeps them.
# The Welcome and Financial pages are deliberately absent: their defaults
# only became shorter (#3091), and the Administrator decided that a running
# site keeps the text it has, even a copy never edited; only a campaign
# created afterwards starts from the shorter one. The Thank You page is
# absent by the same decision (#3092), although its earlier default repeats
# what the page now shows, so a running site's staff review it.
REDRAWN_PAGES = frozenset({"access_denied", "login_help", "ministry"})
# What a redrawn page draws where that is not today's default. A running
# site keeps the text it shows when a default improves (#3090,
# Administrator): an untouched Ministry text from before #2998 draws the one
# that replaced it, as it did, and the #3090 default reaches only campaigns
# created afterwards. The text drawn is one of the slot's RETIRED_PAGES, so it
# is never redrawn itself. The access-denied text is the same (#4383).
REDRAWN_AS = {
    "access_denied": _ACCESS_DENIED_BEFORE_4383,
    "ministry": _MINISTRY_BEFORE_3090,
}


def drawn_page(slot, html, text):
    """The ``(html, text)`` to draw for one stored page.

    A page in ``REDRAWN_PAGES`` that is exactly one of its earlier defaults
    draws today's default instead (or its ``REDRAWN_AS`` text), as
    ``digest_content.default_daily_intro`` matches an untouched digest intro.
    Only drawing changes: the stored copy is never rewritten, it still reads
    as Default text (it matches a retired default), and any edit, however
    small, keeps its own words.
    """
    if slot in REDRAWN_PAGES:
        earlier = (prepare_content(old) for old in RETIRED_PAGES.get(slot, ()))
        if any((html, text) == (prepared.html, prepared.text) for prepared in earlier):
            current = prepare_content(REDRAWN_AS.get(slot, PAGES[slot]))
            return current.html, current.text
    return html, text


def drawn_values(values):
    """A stored content revision's values as drawn (``drawn_page``).

    Emails, and anything that is not a page, are returned unchanged.
    """
    if values is None or values.get("kind") != "page":
        return values
    html, text = drawn_page(values["slot"], values["html"], values["text"])
    return values | {"html": html, "text": text}


def default_data(kind, slot):
    """Return editor form data for one slot's default, as a browser would post it.

    Every default uses the editor's own generated plain text, which writes
    each link as "label: URL", so emails keep their links in both versions.
    """
    if kind == "page":
        return {"html": PAGES[slot], "generate_text": "on", "text": ""}
    if kind == "email":
        return _email_data(EMAILS[slot])
    raise LookupError("Unknown content kind.")


def _email_data(email):
    """Editor form data for one default email, with generated plain text."""
    return {
        "subject": email.subject,
        "html": email.html,
        "generate_text": "on",
        "text": "",
    }


def retired_data(kind, slot):
    """Editor form data for each earlier default of one slot.

    Emails come from RETIRED_EMAILS, pages from RETIRED_PAGES.
    """
    if kind == "page":
        return [
            {"html": html, "generate_text": "on", "text": ""}
            for html in RETIRED_PAGES.get(slot, ())
        ]
    if kind != "email":
        return []
    return [_email_data(email) for email in RETIRED_EMAILS.get(slot, ())]


def default_initial(kind, slot):
    """Unsaved initial editor values that start an empty slot from its default."""
    data = default_data(kind, slot)
    return {name: value for name, value in data.items() if name != "generate_text"} | {
        "generate_text": "generate_text" in data
    }
