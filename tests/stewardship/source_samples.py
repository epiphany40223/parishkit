"""Synthetic ParishSoft source data shared by source and database tests.

The source normalization, giving and loading tests build their inputs from
these, and so do many database tests. They live here, not in those
``test_*.py`` modules, so that an edit to one of those tests does not reach
the shared database builders, which run the whole PostgreSQL group in CI
(``quality_select``, #2844).
"""

from datetime import date
from uuid import uuid4

from parishsoft_samples import family, member, page

from parishkit.parishsoft import ParishSoftData
from parishkit.stewardship.source.windows import GivingPeriod, RefreshWindow

TODAY = date(2026, 9, 11)


def source():
    """Build the shared loader's plain collections without needing its derived links."""
    return ParishSoftData(
        organization_id=5,
        families={
            1: {
                "familyDUID": 1,
                "familyID": 11,
                "registeredOrganizationID": 5,
                "famGroupID": 7,
                "lastName": " Example ",
                "firstName": "Household",
                "primaryAddress1": "1 Example Street",
                "primaryCity": "Town",
                "primaryState": "KY",
                "primaryPostalCode": "40000",
                "primaryPublishAddress": True,
                "eMailAddress": "family@example.org",
            },
            2: {"familyDUID": 2, "registeredOrganizationID": 5, "lastName": "Empty"},
        },
        members={
            3: {
                "memberDUID": 3,
                "familyDUID": 1,
                "firstName": "Member",
                "lastName": "Example",
                "memberType": "Head",
                "memberStatus": "Active",
                "emailAddress": " VALID@EXAMPLE.ORG ; not-an-address ",
                "homePhone": " 202-555-0123 ",
                "family_PublishEMail": False,
                "family_PublishPhone": True,
                "birthdate": date(1960, 1, 1),
            },
        },
        family_groups={7: "Active"},
        family_workgroups={},
        family_workgroup_memberships={},
        member_workgroups={},
        member_workgroup_memberships={},
        member_contactinfos={3: {"memberDUID": 3, "middleName": "Middle"}},
        ministry_types={4: {"id": 4, "name": "Choir"}},
        ministry_type_memberships={
            4: {
                "membership": [
                    {
                        "memberId": 3,
                        "ministryRoleId": 2,
                        "ministryRoleName": "Chairperson",
                        "startDate": "2026-01-01",
                        "endDate": None,
                    },
                ]
            }
        },
        funds={
            9: {
                "fundId": 9,
                "name": "Offertory",
                "active": True,
                "fundStartDate": "2026-01-01T00:00:00",
            }
        },
        pledges={},
        contributions={},
    )


def window(*, year=2026, funds=(9,)):
    """Compare with calendar ``year``; the commitment period is the year after."""
    return RefreshWindow(
        uuid4(),
        tuple(
            GivingPeriod(date(start, 1, 1), date(start, 12, 31), funds)
            for start in (year + 1, year)
        ),
    )


def pledge(identifier=1, **changes):
    """A pledge can be recorded before its effective financial start date."""
    return {
        "pledgeID": identifier,
        "fundID": 9,
        "organizationID": 5,
        "familyID": 1,
        "memberID": None,
        "currentPledgeAmount": 1200,
        "pledgeDate": "2025-11-15",
        "pledgeStartDate": "2026-01-01",
        **changes,
    }


def contribution(identifier=1, **changes):
    """Contribution DTO spelling differs from the pledge response contract."""
    return {
        "contributionID": identifier,
        "fundId": 9,
        "organizationId": 5,
        "familyId": 1,
        "memberId": 3,
        "contributionAmount": 100.25,
        "contributionDate": "2026-08-01",
        **changes,
    }


def provider_pages(*, family_change=None, member_change=None):
    """All core collections are present; the HTTP responses contain no real PII."""
    return [
        [{"organizationID": 5}],
        [
            family()
            | {
                "familyID": 11,
                "registeredOrganizationID": 5,
                "lastName": "Example",
                **(family_change or {}),
            }
        ],
        [],
        [],
        [
            member()
            | {
                "familyDUID": 1,
                "firstName": "Example",
                "memberType": "Head",
                "emailAddress": "example@example.org",
                **(member_change or {}),
            }
        ],
        [],  # end of Members
        [],  # member contact information: zero-origin probe, page 0
        [],  # ... and page 1 (family/member workgroups are not requested)
        page([]),  # ministry types
        [{"fundId": 9, "name": "Offertory", "active": True}],
    ]


def minister(**changes):
    """One row of a Ministry's roster, for the Member of ``provider_pages``."""
    return {
        "memberId": 1,
        "ministryTypeId": 4,
        "ministryRoleId": 2,
        "ministryRoleName": "Member",
        "ministryEventId": None,
        "startDate": "2026-01-01T00:00:00",
        "endDate": None,
        **changes,
    }


def with_roster(values, *rows):
    """Give the fixture one Ministry, "Choir" (4), whose roster is ``rows``."""
    types = 8  # see provider_pages
    ministry = [page([{"id": 4, "name": "Choir"}]), page(list(rows))]
    return values[:types] + ministry + values[types + 1 :]


def with_moved_member(values):
    """Add a second Family (2) to the fixture and put its one Member (1) there."""
    first, person = values[1][0], values[4][0]
    families = [
        first | {"totalResults": 2},
        first | family(2, total=2, row=2) | {"familyID": 12},
    ]
    return [
        values[0],
        families,
        *values[2:4],
        [person | {"familyDUID": 2}],
        *values[5:],
    ]


def with_contact_list(values, *rows):
    """Replace the fixture's empty contact list pages with ``rows``.

    The zero-origin probe reads page 0 and page 1; equal non-empty pages
    prove a one-origin list, which then ends on an empty page 2.
    """
    probe = 6  # see provider_pages
    contact_pages = [list(rows), list(rows), []] if rows else [[], []]
    return values[:probe] + contact_pages + values[probe + 2 :]
