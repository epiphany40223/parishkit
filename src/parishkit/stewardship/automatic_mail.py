"""Ask mail programs to send no automatic answer to an email (#4093).

An invitation to a thousand Families brings back as many out-of-office
replies as there are people away, among the bounces that somebody must read.
Two headers ask for none:

- ``Auto-Submitted: auto-generated`` (RFC 3834): a program wrote this email,
  so no other program should answer it.
- ``X-Auto-Response-Suppress: OOF, AutoReply`` (Microsoft, MS-OXCMAIL): the
  same for Exchange and Outlook. Never ``All``, ``DR`` or ``NDR``: they would
  hold back the bounces too.

Neither changes how the email is shown or what a person's own reply does.

They go on what is sent to many people on a schedule or after an answer:
every email to a Family, Ministry leader emails, report emails, and the
samples of these. **Not** on alerts and security notices: such an address may
open a ticket or page somebody, and those programs often drop an email that
calls itself automatic. An alert must arrive.
"""


def ask_for_no_automatic_reply(message):
    """Add both headers to ``message``, and return it."""
    message["Auto-Submitted"] = "auto-generated"
    message["X-Auto-Response-Suppress"] = "OOF, AutoReply"
    return message
