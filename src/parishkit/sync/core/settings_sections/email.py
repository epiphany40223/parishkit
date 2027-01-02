"""Settings' Email section: the account that sends Sync's email, its name, and
a test message (#2468; providers spec, Mail)."""

import logging
from collections.abc import Callable

from django.http import HttpResponse, HttpResponseRedirect

from parishkit.sync import audit, inplace, mail
from parishkit.sync.core import changes
from parishkit.sync.secrets import slots

from .base import Outcome, Section, me

LOGGER = logging.getLogger(__name__)
NAME = "mail_sender_name"
SCOPE = "https://www.googleapis.com/auth/gmail.send"
CHOOSE = "Choose a Google account first."
CHANGED = (
    "Nothing was sent: these settings changed after you opened this page. Reload it."
)
# The outcome of a test, by ``mail.send_test``'s answer.
WORDS = {
    mail.SENT: "Sent. It should arrive within a minute.",
    mail.BUSY: "Not sent: an earlier test is still waiting for Google. Try again "
    "in a minute.",
    mail.BROKEN: "Not sent, because of an error in Sync. Logs has the details.",
    "bad_key": "Not sent: this key can't be used. Create a new one in Google Cloud "
    "and replace it under Credentials.",
    "refused_key": "Not sent: Google doesn't accept the key or the mailbox. One of "
    "them may be gone. Check both in Google.",
    "clock": "Not sent: this server's clock is wrong, so Google refused. Set the "
    "clock, then try again.",
    # The scope ends it without a full stop, which would be copied with it.
    "not_allowed": "Not sent: this key may not send email yet. In the Workspace "
    "Admin console, under Domain Wide Delegation, give the key's Client ID this "
    f"scope. Google can take up to a day. The scope is {SCOPE}",
    "api_off": "Not sent: the Gmail API is off in the key's Google Cloud project. "
    "Turn it on there, then try again in a few minutes.",
    "no_mailbox": "Not sent: this account has no Gmail mailbox. Replace the "
    "credential with one that acts as a real mailbox.",
    "bad_proxy": "Not sent: Sync can't use this server's proxy for email. The "
    "address in HTTPS_PROXY must begin with http://.",
    "bad_message": "Not sent: Sync can't write to your address. It must be plain, "
    "without accents or quotes.",
    "refused_message": "Not sent: Google refused your address or this sender. Send "
    "yourself an email from that mailbox in Gmail: what Google says there is the "
    "reason.",
    "throttled": "Not sent: this mailbox has sent too much for now. Try again later.",
    "unreachable": "Not sent: Sync couldn't reach Google. Check this server's "
    "connection, then try again.",
    "unclear": "Not sent: Google's answer made no sense. Try again in a few minutes.",
    "delivery_unknown": "Perhaps sent: Google didn't confirm it. Look in your inbox "
    "before you try again.",
}


def version() -> str:
    """The version of the name and of the account, by the credential and when
    its value was set."""
    return inplace.fingerprint(
        [changes.saved_mail_sender(), slots.version(slots.CORE, mail.SLOT)]
    )


def context(request, form: dict) -> dict:
    """The account with its state, the name, and who gets a test message."""
    # Imported here, as that module imports the sections.
    from parishkit.sync.core import credentials_page

    status = slots.status(slots.CORE, mail.SLOT)
    entry = me(request)
    return {
        "mail_account": {  # "account" is the sidebar's
            "credential": status.credential,
            "badge": credentials_page.status_badge(status),
            "notes": account_notes(status, credentials_page.status_notes),
            "url": slots.binding_url(slots.CORE, mail.SLOT),
            "address": mail.address(),
            "unset": status.state == slots.NOT_SET,
        },
        "scope": SCOPE,
        "sender_name": (form["posted"] or {}).get(NAME, changes.saved_mail_sender()),
        "test_to": entry.address if entry else "",
        "test_waits": test_waits(status, form),
    }


def account_notes(status: slots.SlotStatus, words: Callable) -> list[str]:
    """Why the account can't be used, in the Credentials page's ``words``. Not
    that it is unchecked: only the test below can tell whether it may send."""
    if status.state == slots.NOT_SET and not status.stale_kind:
        return ["No email is sent until you choose one."]
    owned = slots.Owned(
        slots.CORE, slots.CORE_LABEL, True, mail.SLOT, slots.CORE_SLOTS[mail.SLOT]
    )
    wrong = status.stale_kind or status.state == slots.UNREADABLE
    return words(owned, status)[:1] if wrong else []


def test_waits(status: slots.SlotStatus, form: dict) -> str:
    """Why no test can be sent now (UI-R-013), or "". It uses what is saved, so
    it waits for a form with edits; ``settings.js`` follows them."""
    if form["stale"]:
        return "Reload the page to send one."
    if status.state != slots.VALID:
        return CHOOSE if status.state == slots.NOT_SET else "Replace the key first."
    return "Save your changes first." if form["posted"] is not None else ""


def save(posted, who: str) -> Outcome:
    """Change the sender's name."""
    refused = changes.set_mail_sender(posted.get(NAME, ""), actor=who)
    return refused, "Saved. The next email uses this name."


def send_test(request) -> HttpResponse:
    """Send a test message to whoever is signed in, and to nobody else.

    It changes nothing that is saved, so its answer is words for the button's
    line alone, and edits on the page stay. Audited, with its outcome.
    """
    script = inplace.is_script_request(request)
    page = HttpResponseRedirect(SECTION.url, status=303)
    if request.method in {"GET", "HEAD"}:
        return page  # sign-in returned here, or an error page was reloaded
    mine = me(request)
    if mine is None or not mine.bound:  # removed or unlinked since the page came
        if script:
            return inplace.refuse(request, 401, "signed_out", inplace.SIGNED_OUT)
        return page
    if request.POST.get("version", "") != version():
        return inplace.refuse(request, 409, "out_of_date", CHANGED) if script else page
    try:
        sender = mail.sender()
        link = request.build_absolute_uri(SECTION.url)
        outcome = mail.send_test(sender, mine.address, link)
    except mail.NotSetUp:
        return inplace.refuse(request, 409, "not_set_up", CHOOSE) if script else page
    except ValueError as error:  # the key is none, or the mailbox (``GmailError``)
        outcome = getattr(error, "code", "bad_key")
    audit.record(
        "mail.test",
        actor=mine.address,
        outcome="ok" if outcome == mail.SENT else "failed",
        details={} if outcome == mail.SENT else {"reason": outcome},
    )
    LOGGER.info("An administrator asked for a test message: %s.", outcome)
    if not script:
        return page
    words = WORDS.get(outcome, WORDS[mail.BROKEN])
    if outcome != mail.SENT:
        return inplace.refuse(request, 400, outcome, words)
    answer = HttpResponse(status=204)
    answer[inplace.STATUS_HEADER] = inplace.encode_status(words)
    return answer


SECTION = Section(
    slug="email",
    title="Email",
    page="sync/settings_page_email.html",
    keys=("mail", NAME),
    region="email-region",
    template="sync/settings_email.html",
    version=version,
    field_ids={NAME: "s-mail-name"},
    shown=(NAME,),
    context=context,
    save=save,
)
