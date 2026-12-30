"""Plain-language help for every initial-setup field, in one reviewable place.

The expected reader is a mid-level IT administrator, not an expert in these
back-end systems, so each entry says what the value is, where to find it, an
example, and how the system uses it. Django renders ``help_text`` under the
field and links it to the control with ``aria-describedby``. Its default
templates mark help text safe, so these strings must never contain markup or
anything derived from input.

Help longer than about one line opens from an "i" button beside the label
(field_tips.py); HINTS names the one line that stays visible for fields whose
format or rule is needed every time.
"""

from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from . import field_tips
from .campaign_forms import MULTI_SELECT_HELP, MULTI_SELECT_HINTS

PARISH = {
    "name": _(
        "The parish name as Families should see it, for example “St. Mary "
        "Catholic Church”. It appears on Family pages, in emails and on reports."
    ),
    "website": _(
        "The parish's public website, for example https://www.yourparish.org/. "
        "Family pages and emails link to it. Use the plain address, without a "
        "user name, “?” or “#” part."
    ),
    "timezone": _(
        "The parish's local time zone, for example America/New_York. Emails "
        "show times in it."
    ),
    "phone": _(
        "The parish office's main telephone number, shown to Families who need "
        "help. Enter the ten-digit US number any common way, for example "
        "(212) 555-1234; it is shown as +1 (212) 555-1234."
    ),
    "online_giving_url": _(
        "Optional. The web page where Families can give online, for example "
        "https://www.yourparish.org/give. It must start with https://. Pages "
        "and emails, such as the submission receipt, can link to it. Leave "
        "empty if the parish has no online giving page."
    ),
}

ACCESS = {
    "staff_addresses": _(
        "Email addresses of the people who get Staff access, one per line, for "
        "example secretary@yourparish.org. Staff see every Family's contact "
        "details and answers and review every Ministry's requests, but cannot "
        "change settings. A Family's pledge needs its own right, given on Users."
    ),
    "ministry_addresses": _(
        "Email addresses of the people who may sign in as Ministry leaders, one "
        "per line. Each sees only the Ministries where they hold one of the "
        "ParishSoft Ministry roles listed in Campaign settings."
    ),
    "admin_addresses": _(
        "People who get full Administrator access, one per line. Administrators "
        "can change every setting, including who has access. Your own access as "
        "the original Administrator is kept automatically."
    ),
}

MAIL = {
    "delegated_email": _(
        "A real, licensed Google Workspace user account that sends the campaign "
        "email, for example stewardship@yourparish.org, not the service "
        "account's own address. The Google Workspace service account acts as "
        "this mailbox through domain-wide delegation (scope "
        "https://mail.google.com/) and sends through the Google Workspace SMTP "
        "relay service, which must allow this mailbox and this server's public "
        "IP address. With comprehensive mail storage on, copies of sent mail "
        "appear in this mailbox's Sent folder."
    ),
    "sender": _(
        "The From address Families see. It must be the delegated mailbox itself "
        "or a “Send mail as” alias already verified in that mailbox's Gmail "
        "settings, for example stewardship@yourparish.org."
    ),
    "sender_name": _(
        "The name mail programs show next to the From address, for example "
        "St. Example Stewardship. Leave empty to use the Parish name."
    ),
    "reply_to": _(
        "Where Families' replies go. Use an address someone reads regularly, "
        "such as the parish office, for example office@yourparish.org."
    ),
}

SLACK = {
    "enabled": _(
        "Posts alerts about problems that need an Administrator to a Slack "
        "channel. Turning Slack off discards any Slack token entered for this "
        "setup."
    ),
    "channel_id": _(
        "The ID (not the name) of the Slack channel for these alerts, for example "
        "C0123456789. In Slack, open the channel, click its name, and copy the "
        "Channel ID shown at the bottom of the About tab. Invite your Slack app's "
        "bot to that channel. Leave empty when Slack is off."
    ),
}

# The Off-site backups (optional) step (#2200); the folder link's help names
# the saved delegated mailbox user, so the form adds it.
BACKUP = {
    "enabled": _(
        "Copies each night's encrypted backup to a folder in your Google "
        "Drive, using the Google Workspace connection set up for mail. You "
        "can turn this on or change the folder later from Off-site backups "
        "(Google Drive) in Integrations."
    ),
    "acknowledged": _(
        "This page's Help says how backups are protected. Required while copies are on."
    ),
}
# The one line that stays under Copy each backup to Google Drive; BACKUP's
# full text opens from the "i" beside its words (#2283). Not in HINTS, which
# is keyed by field name: Slack's switch is also called "enabled".
BACKUP_ENABLED_HINT = _(
    "Copies each night's encrypted backup to a folder in your Google Drive, "
    "using the Google Workspace connection set up for mail."
)

TESTING = {
    "testing_recipient": _(
        "While the system is in Testing mode, every email it sends goes to this "
        "one address instead of to Families. That includes test emails for a "
        "chosen real Family, which contain that Family's real information. Use a "
        "parish mailbox that only trusted people can read, for example "
        "stewardship-testing@yourparish.org."
    ),
}

LOGO = {
    "logo": _(
        "A PNG, JPEG or WebP image of the parish logo, up to 5 MB. It appears in "
        "the header of Family pages and as the browser tab icon; the needed "
        "display sizes are generated automatically. A simple logo on a plain or "
        "transparent background works best."
    ),
}

CREDENTIALS = {
    "parishsoft": {
        "candidate": _(
            "The API key ParishSoft issued to your parish, usually one line of "
            "36 letters, digits and dashes; ask ParishSoft support if you do not "
            "have one. Paste it exactly. It is stored encrypted when you save and "
            "is never displayed again; enter a new one here at any time before "
            "setup finishes to replace it. The system uses the key to read the "
            "parish's Families, Members, Ministries and giving. Writing is off "
            "unless the deployment's parishsoft_publication setting is turned "
            "on; then the system can also write the census changes an "
            "Administrator applies with Update ParishSoft: Members' names, "
            "birth dates, language, email addresses and phone numbers. "
            "After you save it, the system asks ParishSoft which parish "
            "organizations the key reaches, and you then choose your parish's "
            "organization; only that organization's data is ever loaded."
        ),
    },
    "google_workspace": {
        "candidate": _(
            "Paste the entire JSON key file you downloaded for the service "
            "account in Google Cloud, unmodified, from the opening { to the "
            'closing }. It must be a service-account key ("type": '
            '"service_account") that uses Google\'s standard token address '
            "https://oauth2.googleapis.com/token. Create the service account "
            "with no IAM roles. Then, in the Google Workspace Admin console "
            "under Security, Access and data control, API controls, Manage "
            "Domain Wide Delegation, authorize the service account's Client ID "
            "for the scope https://mail.google.com/. Also turn on the SMTP relay "
            "service under Apps, Google Workspace, Gmail, Routing, at the "
            "top-level organization: allow only registered users in your "
            "domains, accept mail only from this server's public IP address, "
            "and require SMTP authentication and TLS. A relay change can take "
            "up to 24 hours to apply. The system uses the key only to "
            "send mail as the delegated mailbox you entered. It is stored "
            "encrypted and never displayed again; paste a new key here to "
            "replace it."
        ),
    },
    "slack": {
        "candidate": _(
            "Your Slack app's Bot User OAuth Token, which starts with xoxb-. Find "
            "it in the app's settings at api.slack.com under OAuth and "
            "Permissions. The app needs the chat:write permission and must be "
            "invited to the alert channel. It is stored encrypted and never "
            "displayed again; enter a new token here to replace it, or leave "
            "this empty to keep the saved one. A new channel ID needs the "
            "token entered again."
        ),
    },
}

# Campaign settings and Create the campaign share this help.
# (It began as the setup wizard's First campaign help; setup collects no
# campaign since #142.)
ADMIN_CAMPAIGN = {
    "name": _(
        "A name Families and Staff will see, for example “2027 Stewardship Renewal”."
    ),
    "year_label": _(
        "Optional. Pages and emails show this where they mention the campaign "
        "year. Leave blank to use the commitment period's year (or the "
        "campaign start year if there's no commitment period); fill in to "
        "override, for example 2027."
    ),
    "timezone": _(
        "The time zone for this campaign's dates and scheduled email times, for "
        "example America/New_York. It can be changed while the campaign is a "
        "draft."
    ),
    "start_date": _(
        "The first day Families can respond. Invitations and reminders must be "
        "scheduled between the start and end dates."
    ),
    "end_date": _("The last day Families can respond."),
    "census": _(
        "Ask Families to review and correct their household and Member details, "
        "such as addresses, telephone numbers and email addresses."
    ),
    "ministry": _(
        "Ask Members which of the Ministries included below they want to join or leave."
    ),
    "financial_enabled": _(
        "Ask Families for a pledge for the commitment period. After "
        "saving, use Share options in the Campaign setup menu to set the "
        "choices Families see for how they will give."
    ),
    "ministry_duids": _(
        "The Ministries Families can choose from. They come from the parish data "
        "you loaded from ParishSoft."
    ),
    "financial_start": _(
        "The first day of the commitment period, the one-year period Families "
        "pledge for and join or leave Ministries for. It may start before, "
        "during or after the campaign, for example January 1, 2027, or July "
        "1, 2027 for a July-to-June fiscal year."
    ),
    "financial_end": _(
        "The last day of that period: the day before the first anniversary of "
        "the start, for example December 31, 2027 for a January 1, 2027 start, "
        "or June 30, 2028 for a July 1, 2027 start."
    ),
    "fund_duids": _(
        "The ParishSoft funds pledges are for and whose giving counts toward "
        "them, for example the weekly offertory fund."
    ),
    "comparison_start": _(
        "The first day of an earlier one-year period to compare against, "
        "usually the year just before the commitment period."
    ),
    "comparison_end": _(
        "The last day of the comparison period, the day before its first anniversary."
    ),
    "comparison_fund_duids": _(
        "The funds whose giving in the comparison period is shown for "
        "comparison, usually the same funds as above."
    ),
    "additional_information": _(
        "Add a final question where Families can write anything else for the "
        "parish. Each new answer creates a follow-up item for Staff."
    ),
}

# The shared campaign form's own help for its multi-select lists says how to
# choose several items. The text above replaces that help, so the
# instructions are repeated after it.
for name in ("ministry_duids", "fund_duids", "comparison_fund_duids"):
    ADMIN_CAMPAIGN[name] = format_lazy("{} {}", ADMIN_CAMPAIGN[name], MULTI_SELECT_HELP)

CONTENT = {
    "subject": _("The subject line of this email."),
    "html": _("The same text with its HTML tags. What you change here shows above."),
    "generate_text": _(
        "A few email programs show only the plain text. Untick this to write your "
        "own; changes to the email text then no longer reach it."
    ),
}


# One visible line for fields whose full help moves into a tip. Keep each to
# the format, example or rule an Admin needs every time they fill it in.
# The setup Parish step's time zone help while no zone is saved (#1330):
# only then does the menu start on the browser's zone. A saved or fixed zone
# keeps the PARISH text above, which says nothing about the browser.
PARISH_NEW_TIMEZONE = _(
    "The parish's local time zone, for example America/New_York. Your "
    "browser's time zone is selected when it is on the list; otherwise choose "
    "one. Emails show times in it."
)

# Create the campaign's time zone help (#1330): its menu starts on the
# browser's zone, unlike Campaign settings, which shows the saved one.
CREATION_TIMEZONE = _(
    "The time zone for this campaign's dates and scheduled email times, for "
    "example America/New_York. Your browser's time zone is selected when it "
    "is on the list, otherwise the parish time zone; choose any time zone. "
    "It can be changed while the campaign is a draft."
)
# Its one visible line (#2130); the rest opens from its "i".
CREATION_TIMEZONE_HINT = _(
    "Starts on your browser's time zone when it is on the list; choose any."
)
# The same for a form that is filled in from last year's file (#527).
LAST_TIMEZONE = _(
    "The time zone for this campaign's dates and scheduled email times, for "
    "example America/New_York. It can be changed while the campaign is a draft."
)
LAST_TIMEZONE_HINT = _("Last year's campaign time zone is selected; choose any.")

HINTS = {
    # Campaign settings' module checkboxes (#2144): one line under each box's
    # words; the rest of ADMIN_CAMPAIGN's help opens from its "i".
    "census": _(
        "Ask Families to review and correct their household and Member details."
    ),
    "financial_enabled": _("Ask Families for a pledge for the commitment period."),
    "additional_information": _(
        "Add a final question where Families can write anything else."
    ),
    "website": _("For example https://www.yourparish.org/"),
    "timezone": _("For example America/New_York."),
    "phone": _("Ten-digit US number, for example (212) 555-1234."),
    "online_giving_url": _("Optional. Must start with https://."),
    "staff_addresses": _("One address per line."),
    "ministry_addresses": _("One address per line."),
    "admin_addresses": _("One address per line."),
    "delegated_email": _("A licensed Workspace user, not the service account."),
    "sender": _("The mailbox itself or one of its verified Gmail aliases."),
    "channel_id": _("For example C0123456789 (the ID, not the name)."),
    "folder_link": _("The folder link from the address bar; it has /folders/."),
    "testing_recipient": _(
        "In Testing mode every email goes to this one address; use a trusted "
        "parish mailbox."
    ),
    "logo": _("PNG, JPEG or WebP, up to 5 MB."),
    "candidate": _("Paste it exactly. It is never displayed again."),
}
# The multi-select lists keep a short how-to visible; the tip has the full text.
HINTS |= MULTI_SELECT_HINTS


def apply(form, texts, *, replace=False):
    """Set help text on the form's fields that do not already explain themselves.

    An existing, more specific help text (for example a slot-specific content
    rule) is kept unless ``replace`` says the generic shared text is superseded.
    Long help then moves into a tip beside the label, leaving its HINTS line.
    """
    for name, text in texts.items():
        field = form.fields.get(name)
        if field is not None and (replace or not field.help_text):
            field.help_text = text
    return field_tips.shorten(form, HINTS)
