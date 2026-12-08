"""The content pages' bindings, pure parts (#879, #1873).

The Pages and emails email tables' Delete takes each chosen email once
(``content_delete_views.chosen_ids``), and the content editor signs its
review with a salt naming one page or email (``content_views.preview_salt``).
The ``content preview`` and ``content confirm`` commands that shared them
were retired by #2780; ``pk-admin post`` submits the pages' own forms
(database/test_admin_generic_content_postgresql.py).
"""

import pytest

from parishkit.stewardship.accounts.content_delete_views import chosen_ids
from parishkit.stewardship.accounts.content_views import preview_salt
from parishkit.stewardship.web.refusals import UserFacingError

REVISION = "00000000-0000-4000-8000-000000000073"
OTHER = "00000000-0000-4000-8000-000000000074"


def test_the_choice_needs_one_email_each_once():
    """The page's own words for no choice and a repeat; ids come back as
    canonical strings."""
    assert chosen_ids([REVISION.upper(), OTHER]) == [REVISION, OTHER]
    with pytest.raises(UserFacingError, match="at least one"):
        chosen_ids([])
    with pytest.raises(UserFacingError, match="more than once"):
        chosen_ids([REVISION, REVISION])


def test_the_salt_names_one_page_or_email():
    """The editor's salt: campaign, kind, slot, revision."""
    assert preview_salt("c", "email", "initial", None) == (
        "stewardship-content-preview-v1:c:email:initial:None"
    )
    assert preview_salt("c", "email", "initial", REVISION) != preview_salt(
        "c", "email", "initial", None
    )
