"""Google Account guidance for people whose address is not a Gmail address.

The Admin portal signs in with Google only, and a user's address must have a
Google Account. Many volunteer Ministry leaders use addresses at other
providers that have none, and Google refuses such an address before the
portal ever sees it (#1593). This short wording is the one copy of what to tell
them: the leader email (#1592) reuses these strings rather than restating
them, and the Users help topic (``help/en/users.md``) repeats
``WHICH_ADDRESS`` word for word for an Administrator to pass on, which
test_google_account_help.py checks, and says whom to ask in its own words
(#3196: the Users page's About panel drew both until then). The
Admin "No access with this account" page carries its own wording with the
verified address instead (#2116). The admin-portal spec's "Login and denial
behavior" section describes where it appears; the Admin login page keeps
only its button and the Family portal link (#2115).
"""

from django.utils.translation import gettext_lazy as _

WHICH_ADDRESS = _(
    "Sign in with the email address the parish gave access to. It doesn't "
    "have to be a Gmail address, but it needs a Google Account."
)
# The Administrator removed the "create a Google Account first" paragraph
# and its Google help link (#2115); the leader sign-in guide keeps that
# fuller help for an Administrator to send.
STILL_STUCK = _(
    "Still can't sign in? Ask the parish staff member who manages access to "
    "this portal."
)
