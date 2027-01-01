"""Plain-language detail for one operational log entry (#633).

``log_descriptions`` says what an entry type means; this module reads one
entry's stored context and says what happened this time: what failed or was
late, by how much, and what happens next. It reads only the closed fields of
``audit.schemas``, so the sentence can never carry a name, an address or
exception text. An entry whose context it does not recognize (an older entry
or a type with nothing to add) gets no sentence; the page still lists its
recorded fields.
"""

from datetime import time

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from parishkit.stewardship.jobs.operational_content import (
    AUTOMATION_KINDS,
    RECOVERED_KINDS,
    RESOLVED_INSTRUCTIONS,
    TITLES,
    IncidentKind,
)
from parishkit.stewardship.update_policy import line_values
from parishkit.stewardship.web.dates import format_time

# What failed, for each ``failure`` word (audit.schemas.FAILURES, pinned by a
# test). Each says what went wrong, and where an Administrator can act.
FAILURE_TEXT = {
    "organization_mismatch": gettext_lazy(
        "ParishSoft answered for a different organization than the one configured."
    ),
    "destructive_change": gettext_lazy(
        "The ParishSoft data would have removed an unusually "
        "large share of the current data."
    ),
    "shifted_scan": gettext_lazy(
        "ParishSoft's data changed while it was being downloaded, so the "
        "download was not used."
    ),
    "invalid_payload": gettext_lazy(
        "ParishSoft returned a record the system could not accept."
    ),
    "incomplete_collection": gettext_lazy(
        "ParishSoft returned fewer records than it said it had."
    ),
    "invalid_response": gettext_lazy(
        "ParishSoft returned an answer that was not valid data."
    ),
    "lease_unavailable": gettext_lazy(
        "Another ParishSoft refresh or cleanup was already running."
    ),
    "configuration_activating": gettext_lazy(
        "A settings change was still taking effect."
    ),
    "configuration_busy": gettext_lazy(
        "A settings change was being installed at the same time."
    ),
    "scope_changed": gettext_lazy(
        "The ParishSoft settings changed while the data was read."
    ),
    "credential_unreadable": gettext_lazy(
        "The stored ParishSoft key could not be read."
    ),
    "credential_changed": gettext_lazy(
        "The ParishSoft key changed while the data was read."
    ),
    "provider_status": gettext_lazy("ParishSoft answered with an error."),
    "provider_timeout": gettext_lazy(
        "ParishSoft did not answer, or the load did not finish, in time. Check "
        "how long full loads take against their 15-minute limit, and whether "
        "ParishSoft is slow."
    ),
    "provider_unreachable": gettext_lazy("ParishSoft could not be reached."),
    "source_configuration": gettext_lazy(
        "The configured ParishSoft settings were refused; "
        "check the ParishSoft settings."
    ),
    "organization_changed": gettext_lazy(
        "The configured ParishSoft organization no longer "
        "matches the current data; check the ParishSoft settings."
    ),
    "source_health_check": gettext_lazy("The ParishSoft health check could not run."),
    "mail_health_check": gettext_lazy("The email health check could not run."),
    "due_work_health_check": gettext_lazy(
        "The scheduled-work health check could not run, or the step that takes "
        "in critical problems for the alerts and ends past ones."
    ),
    "backup_health_check": gettext_lazy("The backup health check could not run."),
    "web_health_check": gettext_lazy("The web server health check could not run."),
    "submit_health_check": gettext_lazy(
        "The check on Families whose submit failed could not run."
    ),
    "update_health_check": gettext_lazy(
        "The check on the server's updates could not run."
    ),
    "disk_health_check": gettext_lazy(
        "The check of the server's disk space could not run."
    ),
    "web_unresponsive": gettext_lazy(
        "The web server did not answer its health check. If the site doesn't "
        "open, call your IT person, who can restart web and read its log."
    ),
    "export_cleanup": gettext_lazy(
        "Removing an expired report download kept failing; use "
        "Retry export cleanup on its task page after fixing the cause."
    ),
    "export_discard": gettext_lazy(
        "The saved data of some ended report downloads could not be "
        "discarded this time; it is tried again every minute."
    ),
    "fact_verification": gettext_lazy("Checking the report totals could not finish."),
    "report_facts": gettext_lazy(
        "Updating the report totals failed on every attempt, so reports "
        "keep the totals from the last update that finished until a later "
        "update succeeds. Report this entry with its correlation id."
    ),
    "source_retention": gettext_lazy(
        "Removing old ParishSoft copies failed this time."
    ),
    "family_engagement": gettext_lazy(
        "A Family's sign-in or form opening could not be "
        "recorded for response reporting."
    ),
    "alert_mail": gettext_lazy("An Administrator alert email could not be sent."),
    "security_mail": gettext_lazy("A security notice email could not be sent."),
    "slack_alert": gettext_lazy("A Slack alert could not be sent."),
    "smtp_systemic": gettext_lazy(
        "The mail provider refused mail for the whole account, or one email "
        "after another; System health says what to do."
    ),
    "smtp_unavailable": gettext_lazy(
        "The mail provider was unavailable for several emails in a row."
    ),
    "admin_command": gettext_lazy(
        "An Admin command-line command failed unexpectedly; nothing was "
        "changed. Retry it once, then report it with its correlation id."
    ),
    "admin_command_outcome_unknown": gettext_lazy(
        "An Admin command-line command failed unexpectedly after it may have "
        "made its change; read the status before retrying, and report it "
        "with its correlation id."
    ),
    "retry_refusal": gettext_lazy(
        "A follow-up to an email's addresses refused for now recorded an "
        "address as refused permanently but could not set it aside, so it "
        "is still one of the Family's recipients until a later email is "
        "refused there too. The email's Mail message page labels the "
        "address refused permanently; check it, and report this entry with "
        "its correlation id."
    ),
    "digest_funnel_chart": gettext_lazy(
        "The daily report's Response funnel chart could not be drawn after "
        "every retry, so the report was sent without its charts; its tables "
        "still have every number."
    ),
    "digest_activity_chart": gettext_lazy(
        "A report email's Daily participation chart (in older entries, the "
        "daily report's Response activity chart) could not be drawn after "
        "every retry, so the report was made without it."
    ),
    "digest_comparison_chart": gettext_lazy(
        "A daily report chart comparing past campaigns could not be drawn "
        "after every retry, so the report was sent without its charts; its "
        "figures still have every number."
    ),
}

# Which check found a shifted ParishSoft read (#2911; audit.schemas
# SHIFT_CHECKS, pinned by a test), as a lowercase clause after "Details:".
# A dangling reference is not data changing mid-read, so its entry gets
# its own sentence instead (REFERENCE_TEXT) and no clause.
SHIFT_TEXT = {
    "repeated_identity": gettext_lazy(
        "a record came back on two pages (records moved or were edited between pages)"
    ),
    "total_changed": gettext_lazy(
        "the number of records changed between pages (records were added or deleted)"
    ),
    "order_discontinuous": gettext_lazy(
        "the records' position numbers skipped or repeated between pages"
    ),
    "count_mismatch": gettext_lazy(
        "fewer or more records came back than ParishSoft said it had"
    ),
    "contact_list_short": gettext_lazy(
        "the Member contact list left out many more Members than last time"
    ),
    "giving_changed": gettext_lazy(
        "a gift or pledge came back from the reads of two funds (it was "
        "moved to another fund in between)"
    ),
}
# A shifted read whose check is a dangling reference (#2911): a ParishSoft
# record points to one ParishSoft's own lists do not include. Brief when
# someone adds a record mid-download; lasting when a record needs
# correcting, which the entry's record names (RECORD_TEXT).
REFERENCE_TEXT = gettext_lazy(
    "A ParishSoft record points to a Family, Member or Ministry that "
    "ParishSoft's own lists do not include, so the download was not used. "
    "That can happen briefly if someone adds a record during the download; "
    "if it keeps happening, a record in ParishSoft needs correcting."
)
# The record a dangling reference names (#2911; source.canonical
# RECORD_KINDS, pinned by a test): its kind and numeric ParishSoft ID, to
# look up in ParishSoft.
RECORD_TEXT = {
    "contribution": gettext_lazy("the record: contribution %(id)d"),
    "pledge": gettext_lazy("the record: pledge %(id)d"),
    "member": gettext_lazy("the record: Member %(id)d"),
    "ministry": gettext_lazy("the record: the roster of Ministry %(id)d"),
    "roster_member": gettext_lazy("the record: Member %(id)d on a Ministry roster"),
    "workgroup_family": gettext_lazy("the record: Family %(id)d in the %(workgroup)s"),
}
# The ParishSoft collection a shifted read was reading (#2911; audit.schemas
# SOURCE_COLLECTIONS, pinned by a test), in words.
COLLECTION_TEXT = {
    "families": gettext_lazy("Families"),
    "members": gettext_lazy("Members"),
    "member_contactinfos": gettext_lazy("Member contact details"),
    "family_workgroups": gettext_lazy("Family WorkGroups"),
    "family_workgroup_memberships": gettext_lazy("Family WorkGroup members"),
    "member_workgroups": gettext_lazy("Member WorkGroups"),
    "member_workgroup_memberships": gettext_lazy("Member WorkGroup members"),
    "ministry_types": gettext_lazy("Ministries"),
    "ministry_roster": gettext_lazy("Ministry rosters"),
    "pledges": gettext_lazy("pledges"),
    "contributions": gettext_lazy("contributions"),
}

# A closed provider result (audit.schemas.REASONS), in words.
REASON_TEXT = {
    "no_deliverable_recipient": gettext_lazy("no address could receive it"),
    "smtp_transient": gettext_lazy("a temporary refusal"),
    "smtp_unavailable": gettext_lazy("the provider was unavailable"),
    "smtp_permanent": gettext_lazy("a permanent refusal"),
    "smtp_systemic": gettext_lazy("a refusal that stopped all sending"),
    "smtp_delivery_unknown": gettext_lazy("no confirmation either way"),
    "preparation_failed": gettext_lazy("the email could not be prepared"),
    "slack_not_sent": gettext_lazy("Slack was not reached or did not accept it"),
    "slack_delivery_unknown": gettext_lazy("Slack did not confirm it either way"),
}


# Why an Admin input was refused, for each closed reason code
# (``audit.refusal_context.REASONS``, pinned by a test): a lowercase clause,
# read in parentheses after what was refused (#2114). ``unclassified`` has
# none; its entry says its error codes instead, or, when an exception
# refused it, UNEXPECTED_REFUSAL (never the exception's Python name).
UNEXPECTED_REFUSAL = gettext_lazy("something unexpected went wrong while checking it")
REFUSAL_TEXT = {
    "stale_page": gettext_lazy(
        "the page was out of date; something changed since it was opened"
    ),
    "unexpected_fields": gettext_lazy("the form sent fields the page does not have"),
    "expired_preview": gettext_lazy("the review was too old or had changed"),
    "bad_signature": gettext_lazy("the review could not be verified"),
    "fresh_authentication_required": gettext_lazy(
        "the person had to confirm it was them first"
    ),
    "csrf_failed": gettext_lazy(
        "the form's security check failed, often an old or reopened tab"
    ),
    "denied": gettext_lazy("the person's role does not allow it"),
    "gone": gettext_lazy("the action has been retired or belongs to another campaign"),
    "campaign_zone_not_parish": gettext_lazy(
        "the campaign must use the parish's time zone"
    ),
    "image_too_large": gettext_lazy("the file is larger than the limit"),
    "image_unsupported": gettext_lazy("the file is not an image the page accepts"),
    "drive_not_in_local": gettext_lazy(
        "Google Drive backups are not available in this installation"
    ),
    "workspace_mail_missing": gettext_lazy(
        "Google Workspace mail is not set up for this installation"
    ),
    "drive_folder_missing": gettext_lazy("the Google Drive folder was not found"),
    "drive_folder_link_invalid": gettext_lazy(
        "the Google Drive folder link was not one the page accepts"
    ),
    "test_pending": gettext_lazy("a test email was still on its way"),
    "test_result_uncertain": gettext_lazy(
        "the mail provider left a test email's result uncertain"
    ),
    "pairing_code_refused": gettext_lazy(
        "the automation access code was not recognized"
    ),
    "release_refused": gettext_lazy("the restored site's state refused the release"),
    "resend_refused": gettext_lazy("the restored site's state refused the resend"),
    "production_only": gettext_lazy("only the server operator may do this"),
    "send_time_passed": gettext_lazy(
        "the reviewed send time had passed; review it again"
    ),
    "send_work_blocks": gettext_lazy("sending in progress blocked the change"),
    "site_busy": gettext_lazy("another change was being applied"),
    "resume_refused": gettext_lazy("something had to be done before mail resumed"),
    "change_waiting": gettext_lazy(
        "a change to the campaign's email was waiting to be applied"
    ),
    "recipient_leaving": gettext_lazy(
        "a change that takes the email's recipient away was waiting to be applied"
    ),
    "sample_in_testing": gettext_lazy(
        "in Testing an email is tried with real Families, not a made-up one"
    ),
    "go_live_running": gettext_lazy("go-live was in progress"),
    "send_again_unavailable": gettext_lazy(
        "the email could not be sent again at that time"
    ),
    "send_stopped": gettext_lazy("the email's send was stopped"),
    "invitation_after_reminder": gettext_lazy(
        "the Family's invitation reached it after this reminder's time"
    ),
    "later_reminder": gettext_lazy(
        "a later reminder had reached the Family, or may have"
    ),
    "newer_invitation": gettext_lazy("a newer invitation had been made for the Family"),
    "publication_off": gettext_lazy("Update ParishSoft is switched off"),
    "publication_nothing_approved": gettext_lazy(
        "nothing was Ready to update in ParishSoft"
    ),
    "publication_running": gettext_lazy("a ParishSoft update was still running"),
    "publication_campaign_held": gettext_lazy(
        "other campaign work was holding the campaign"
    ),
    "publication_testing": gettext_lazy("Testing mode does not update ParishSoft"),
    "publication_nothing_to_write": gettext_lazy(
        "the plan had nothing to write to ParishSoft"
    ),
    "publication_plan_expired": gettext_lazy("the update plan was too old"),
    "publication_plan_changed": gettext_lazy(
        "the update plan changed since it was checked"
    ),
    "publication_plan_superseded": gettext_lazy(
        "a newer update plan replaced this one"
    ),
    "publication_overlap": gettext_lazy(
        "another update plan was still writing its changes"
    ),
    "publication_finished": gettext_lazy("nothing was left unfinished to run again"),
    "publication_stopped": gettext_lazy(
        "an update stopped before finishing; run it again first"
    ),
    "publication_checking": gettext_lazy("a check of ParishSoft was still running"),
    "usage": gettext_lazy("the command was not used as documented"),
    "configuration": gettext_lazy("the installation's settings did not allow it"),
    "credential_mismatch": gettext_lazy(
        "the stored credentials did not match the settings"
    ),
}


def duration(seconds):
    """A whole-second duration as "45 s", "17 min" or "2 h 5 min"."""
    seconds = max(0, int(seconds))
    if seconds < 120:
        return _("%(count)d s") % {"count": seconds}
    minutes = seconds // 60
    if minutes < 120:
        return _("%(count)d min") % {"count": minutes}
    hours, minutes = divmod(minutes, 60)
    if not minutes:
        return _("%(hours)d h") % {"hours": hours}
    return _("%(hours)d h %(minutes)d min") % {"hours": hours, "minutes": minutes}


def _int(context, key):
    """A stored non-negative whole number, or None."""
    value = context.get(key)
    return value if type(value) is int and value >= 0 else None


def _words(identifier):
    """An identifier word as lowercase words, e.g. "outbox delivery"."""
    return identifier.replace("_", " ")


def _late(context):
    """Scheduled work or a campaign boundary that ran late (``due_work``).

    A duration or limit the entry did not record is left out of the
    sentence rather than shown as zero.
    """
    limit = _int(context, "limit_seconds")
    against = (
        " " + _("(the limit is %(limit)s)") % {"limit": duration(limit)}
        if limit is not None
        else ""
    )
    lag = _int(context, "lag_seconds")
    if "occurrence_id" in context and lag is not None:
        return (
            _("A campaign start or close ran %(lag)s after it was due")
            % {"lag": duration(lag)}
            + against
            + "."
        )
    remaining = _int(context, "remaining_count")
    count = _int(context, "count")
    if "definition_id" in context and remaining is not None:
        done = _int(context, "done_count")
        facts = [
            _("%(remaining)d still to send") % {"remaining": remaining}
            if done is None
            else _("%(remaining)d still to send and %(done)d done")
            % {"remaining": remaining, "done": done}
        ]
        # Preparing and sending are judged apart (#4492), and a reminder's
        # preparing is due well before the reminder itself.
        preparing = context.get("task_type") == "family_mail_prepare"
        stall = _int(context, "stall_seconds")
        if stall is not None:
            words = (
                _("nothing prepared for %(time)s")
                if preparing
                else _("nothing finished for %(time)s")
            )
            facts.append(words % {"time": duration(stall)})
        elapsed = _int(context, "elapsed_seconds")
        if elapsed is not None:
            words = (
                _("%(time)s after preparing was due")
                if preparing
                else _("%(time)s after it fell due")
            )
            facts.append(words % {"time": duration(elapsed)})
        text = (
            _("A bulk Family send fell behind: %(facts)s")
            % {"facts": ", ".join(str(fact) for fact in facts)}
            + against
            + "."
        )
    elif count is not None and type(context.get("task_type")) is str:
        text = ngettext(
            "%(count)d %(type)s task started late",
            "%(count)d %(type)s tasks started late",
            count,
        ) % {"count": count, "type": _words(context["task_type"])}
        if lag is not None:
            text += "; " + (
                ngettext("it waited %(lag)s", "the longest waited %(lag)s", count)
                % {"lag": duration(lag)}
            )
        text += against + "."
    elif limit is not None:
        # The scan recorded only its limit (#633): what was late could not be
        # put into words.
        text = (
            _("Scheduled work was later than its limit; what was late was not recorded")
            + against
            + "."
        )
    else:
        return None
    others = _int(context, "other_late_count")
    if others:
        text += " " + ngettext(
            "%(count)d other task was also late.",
            "%(count)d other tasks were also late.",
            others,
        ) % {"count": others}
    return text + " " + _("System logs records when it is back on time.")


def _next(context):
    """What happens after a failure: retried when, or given up."""
    outcome = context.get("outcome")
    attempt = _int(context, "attempt")
    if outcome == "retry":
        retry = _int(context, "retry_seconds")
        limit = _int(context, "attempt_limit")
        if retry is not None and attempt and limit:
            return _(
                "It will be tried again in %(wait)s (attempt %(attempt)d of %(limit)d "
                "failed)."
            ) % {"wait": duration(retry), "attempt": attempt, "limit": limit}
        if retry is not None:
            return _("It will be tried again in %(wait)s.") % {"wait": duration(retry)}
        return _("It will be tried again.")
    if outcome == "failed":
        if attempt:
            return _(
                "It will not be retried automatically (attempt %(attempt)d failed)."
            ) % {"attempt": attempt}
        return _("It will not be retried automatically.")
    if outcome == "denied":
        return _("The data was not used; it is checked again on the next run.")
    if outcome == "cancelled":
        return _("The work was cancelled.")
    return ""


def _command_line(context):
    """An Admin command-line entry's command as typed, or None.

    ``command`` is a catalog name (a closed word list) or a generic verb,
    whose page is its own ``page`` key (#2892): ``post delivery_control``
    reads as the operator typed it, the page by its URL name, as the
    generic interface names it.
    """
    command = context.get("command")
    if type(command) is not str:
        return None
    page = context.get("page")
    return f"{command} {page}" if type(page) is str else command


def _failure(context):
    """What failed (``failure``) and what happens next."""
    failure = context.get("failure")
    text = FAILURE_TEXT.get(failure) if type(failure) is str else None
    if text is None:
        return None
    shift = context.get("shift")
    if failure == "shifted_scan" and shift == "dangling_reference":
        # Not data changing mid-read: its own sentence (#2911).
        text = REFERENCE_TEXT
    parts = [str(text)]
    facts = []
    shift = SHIFT_TEXT.get(shift) if type(shift) is str else None
    if shift is not None:
        facts.append(str(shift))
    collection = context.get("collection")
    collection = COLLECTION_TEXT.get(collection) if type(collection) is str else None
    if collection is not None:
        facts.append(_("while reading %(collection)s") % {"collection": collection})
    record = context.get("record_kind")
    record = RECORD_TEXT.get(record) if type(record) is str else None
    record_id = _int(context, "record")
    if record is not None and record_id is not None:
        # The WorkGroup's displayed name has one source (#1061); the other
        # kinds ignore it.
        from parishkit.stewardship.campaigns.configuration import (
            REMINDER_WORKGROUP_NAME,
        )

        facts.append(
            str(record) % {"id": record_id, "workgroup": _(REMINDER_WORKGROUP_NAME)}
        )
    command = _command_line(context)
    if command is not None:
        facts.append(_("command: %(command)s") % {"command": command})
    status = _int(context, "status")
    if status is not None:
        facts.append(_("HTTP status %(status)d") % {"status": status})
    reason = context.get("reason")
    reason = REASON_TEXT.get(reason) if type(reason) is str else None
    if reason is not None:
        facts.append(str(reason))
    count = _int(context, "count")
    if count and count > 1:
        facts.append(_("%(count)d failures") % {"count": count})
    kind = context.get("failure_kind")
    if type(kind) is str:
        facts.append(_("category: %(kind)s") % {"kind": _words(kind)})
    if facts:
        parts.append(
            _("Details: %(facts)s.") % {"facts": "; ".join(str(f) for f in facts)}
        )
    parts.append(_next(context))
    return " ".join(str(part) for part in parts if part)


def _recovered(context):
    """An incident that ended (``recovery``).

    A kind whose end needs follow-up (``RESOLVED_INSTRUCTIONS``, such as a
    backup key change, which ends when the change is no longer recent, not
    when anyone checked the key) says "ended" with that instruction, never
    "recovered", unless a check proved its end (``RECOVERED_KINDS``).
    Automation notices get no recovery entry (the trigger leaves them out);
    an old one gets no sentence either.
    """
    kind = context.get("incident_kind")
    try:
        kind = IncidentKind(kind) if type(kind) is str else None
    except ValueError:
        kind = None
    if kind is None or kind in AUTOMATION_KINDS:
        return None
    title = _(TITLES[kind])
    instruction = RESOLVED_INSTRUCTIONS.get(kind)
    if instruction is None or kind in RECOVERED_KINDS:
        text = _("Recovered: “%(title)s” has ended") % {"title": title}
    else:
        text = _("Ended: “%(title)s”") % {"title": title}
    elapsed = _int(context, "elapsed_seconds")
    count = _int(context, "count")
    if elapsed is not None:
        text += " " + _("after %(time)s") % {"time": duration(elapsed)}
    if count:
        text += " " + ngettext(
            "(seen %(count)d time)", "(seen %(count)d times)", count
        ) % {"count": count}
    text += "."
    if instruction is not None:
        text += " " + _(instruction)
    if "log_id" in context:
        text += " " + _("Show related entries lists the entry that opened it.")
    return text


def _listed(context, key):
    """The text words stored in the list ``key``, in words; [] otherwise."""
    value = context.get(key)
    if type(value) is not list:
        return []
    return [_words(item) for item in value if type(item) is str]


def _place(context):
    """Where an Admin input was refused: its page's title, or its command.

    The page is the entry's resolved URL name, named as the Admin trail
    names it (``admin_navigation.PAGES``); a page with no title there is
    "An Admin page" rather than its internal name.
    """
    command = _command_line(context)
    if command is not None:
        return _("pk-admin %(command)s") % {"command": command}
    # Imported here: navigation loads the URL configuration's modules,
    # which this module must not need at import time.
    from parishkit.stewardship.accounts.admin_navigation import PAGES

    route = context.get("route")
    name = route.removeprefix("admin:") if type(route) is str else ""
    page = PAGES.get(name) if route != name else None
    return str(page.label) if page is not None else _("An Admin page")


def _why(context):
    """The refusal's reason in words, or its error codes, or a plain sentence
    when an exception refused it with no reason of its own (``unclassified``);
    None if none of these. The exception's class is a programmer's name, so
    it stays in the download's details and is not read out here."""
    text = REFUSAL_TEXT.get(context.get("reason"))
    if text is not None:
        return str(text)
    codes = _listed(context, "codes")
    if codes:
        return ", ".join(codes)
    if type(context.get("exception_class")) is str:
        return str(UNEXPECTED_REFUSAL)
    return None


def _megabytes(value):
    """A byte count as stored (digits), in megabytes for reading: "5 MB",
    "2.5 MB"; None for anything that is not a byte count."""
    if type(value) is not str or not value.isdigit():
        return None
    number = f"{int(value) / (1024 * 1024):.1f}".removesuffix(".0")
    return _("%(number)s MB") % {"number": number}


def _setting(context):
    """The entry's expected and actual setting values in words, or None.

    An image's limit and size are stored in bytes and read as "limit 5 MB,
    file 8 MB"; any other setting (a time zone) as "expected …, got …".
    """
    expected, actual = context.get("expected"), context.get("actual")
    if type(expected) is not str or type(actual) is not str:
        return None
    if context.get("reason") == "image_too_large":
        limit, size = _megabytes(expected), _megabytes(actual)
        if limit and size:
            return _("limit %(limit)s, file %(size)s") % {"limit": limit, "size": size}
    return _("expected %(expected)s, got %(actual)s") % {
        "expected": expected,
        "actual": actual,
    }


def _refused(context):
    """A refused Admin input (``refusal``, #1403, #2114).

    Built only from the entry's closed values: "Create the campaign: Time
    zone refused (the campaign must use the parish's time zone; expected
    Africa/Abidjan, got America/New_York)." Field names are the form's own,
    in words; nothing the person entered is ever in the entry. A ``capped``
    entry adds that later refusals in its window were not kept here.
    """
    if not any(type(context.get(key)) is str for key in ("route", "command")):
        return None
    what = ", ".join(_listed(context, "fields"))
    what = (what[:1].upper() + what[1:] + " " + _("refused")) if what else _("Refused")
    facts = [fact for fact in (_why(context),) if fact]
    count = _int(context, "unexpected_count")
    if count:
        facts.append(
            ngettext("%(count)d unexpected field", "%(count)d unexpected fields", count)
            % {"count": count}
        )
    setting = _setting(context)
    if setting:
        facts.append(setting)
    text = _place(context) + ": " + what
    if facts:
        text += " (" + "; ".join(facts) + ")"
    text += "."
    if context.get("capped") is True:
        text += " " + _(
            "This person's further refusals at this level were not kept here "
            "for the rest of the ten-minute window."
        )
    return text


def _submit(context):
    """A Family's submit that failed (``family_submit``, #3317): which Family,
    in which mode, and the failure's category, class and database code."""
    duid = _int(context, "family_duid")
    if duid is None:
        return None
    testing = context.get("mode") == "testing"
    if context.get("route") == "family:submit:ministry":
        text = (
            _(
                "The test answers of Family DUID %(duid)s were saved, except "
                "their Ministry changes (Testing)."
            )
            if testing
            else _(
                "The response of Family DUID %(duid)s was saved, except their "
                "Ministry changes."
            )
        )
    else:
        text = (
            _("Family DUID %(duid)s could not submit their test answers (Testing).")
            if testing
            else _("Family DUID %(duid)s could not submit their response.")
        )
    text %= {"duid": duid}
    facts = []
    if type(context.get("failure_kind")) is str:
        facts.append(
            _("category: %(kind)s") % {"kind": _words(context["failure_kind"])}
        )
    if type(context.get("error_class")) is str:
        facts.append(_("error: %(name)s") % {"name": context["error_class"]})
    if type(context.get("sqlstate")) is str:
        facts.append(_("database code %(code)s") % {"code": context["sqlstate"]})
    if facts:
        text += " " + _("Details: %(facts)s.") % {"facts": "; ".join(facts)}
    return text


def update_facts(values):
    """A recorded line of the server's update settings (#3214;
    ``update_policy.line_values``) in the words of the settings' own labels,
    in their order: the label and what is chosen."""
    switch = {"on": _("on"), "off": _("off")}
    often = {
        "hourly": _("every hour between these times"),
        "daily": _("once a day"),
        "weekly": _("once a week, on %(day)s") % {"day": _(values["day"].capitalize())},
    }
    start, end = (
        format_time(time.fromisoformat(value)) for value in values["window"].split("-")
    )
    opens = _("%(start)s and %(end)s, %(zone)s")
    if start == end:
        # The whole day (``update_policy.problem``).
        opens = _("any time of day, %(zone)s")
    days = int(values["wait"])
    return {
        _("Check for new releases"): switch[values["check"]],
        _("Install updates automatically"): switch[values["install"]],
        _("How often"): often[values["cadence"]],
        _("Start between"): opens
        % {"start": start, "end": end, "zone": values["zone"]},
        _("Wait after a release is published"): ngettext(
            "%(count)d day", "%(count)d days", days
        )
        % {"count": days},
        _("Hold all updates during the campaign"): switch[values["hold"]],
    }


def update_settings(context):
    """What a save of the server's update settings changed (#3214), old and new,
    or all of them when it replaced nothing usable or changed none (it wrote an
    old time zone's present name); None for any other record."""
    if type(context) is not dict:
        return None
    after = line_values(context.get("update_settings"))
    if after is None:
        return None
    now = update_facts(after)
    before = line_values(context.get("previous_update_settings"))
    old = now if before is None else update_facts(before)
    facts = [
        f"{label}: {old[label]} → {value}"
        for label, value in now.items()
        if value != old[label]
    ]
    if not facts:
        facts = [f"{label}: {value}" for label, value in now.items()]
        return _("Saved: %(facts)s.") % {"facts": "; ".join(facts)}
    return _("Changed: %(facts)s.") % {"facts": "; ".join(facts)}


def update_run(event, context):
    """What a run of the server's updater did (#3214), with its versions; None for
    any other record, or for one without the versions its sentence names."""
    if type(context) is not dict:
        return None
    before, after = (context.get(name) for name in ("update_from", "update_to"))
    versions = {"before": before, "after": after}
    if event == "server_update_stopped" and after:
        return _("Version %(after)s was not installed.") % versions
    if not before or not after:
        return None
    if event == "server_update_installed":
        return _("Updated from version %(before)s to %(after)s.") % versions
    if event == "server_update_went_back":
        return _("Put back from version %(before)s to %(after)s.") % versions
    if event == "server_update_rolled_back":
        text = _(
            "The update from version %(before)s to %(after)s failed, so this site "
            "went on with %(before)s."
        )
    elif event in ("server_update_unsettled", "server_update_failed"):
        text = _("The update from version %(before)s to %(after)s did not finish.")
    else:
        return None
    step = context.get("update_step")
    if step:
        stopped = _("It stopped at the step “%(step)s”.") % {"step": _words(step)}
        return f"{text % versions} {stopped}"
    return text % versions


def explain(schema, context):
    """The plain-language detail of one operational entry, or None.

    ``schema`` is the stored context schema, which says which fields to read.
    """
    if type(context) is not dict or not context:
        return None
    if schema == "due_work":
        return _late(context)
    if schema == "failure":
        return _failure(context)
    if schema == "recovery":
        return _recovered(context)
    if schema == "refusal":
        return _refused(context)
    if schema == "family_submit":
        return _submit(context)
    return None
