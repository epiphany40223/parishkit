#!/usr/bin/env python3
"""Run a manual read-only ParishSoft connectivity smoke test."""

from __future__ import annotations

import argparse
from pathlib import Path

from parishkit.parishsoft import ParishSoftClient, ParishSoftConfig


def count_items(payload) -> int:
    """Count items returned by a ParishSoft endpoint."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return len(payload["data"])
    return len(payload)


def organization_field_counts(rows, org_id: int) -> str:
    """Count, per organization field, the rows naming ``org_id`` (#1554).

    Counts only: no other organization's ID, and no record values.
    """
    fields = ("organizationID", "ownerOrganizationID", "registeredOrganizationID")
    counts = ", ".join(
        f"{field}={sum(1 for row in rows if row.get(field) == org_id)}"
        for field in fields
    )
    return f"{len(rows)} rows; equal to the organization: {counts}"


def check_list(name, one, whole, skipped) -> bool:
    """Compare a list's one-row page with the whole list (#2729).

    ``one`` is the answer to a request for one row, ``whole`` the rows the
    shared client read and ``skipped`` how many it dropped as another
    organization's. Prints counts only, and returns whether the page held at
    most one row and the whole list matches the total that page gave.
    """
    rows = count_items(one)
    if isinstance(one, dict):
        total = one["pagingInfo"]["totalRecords"]
    else:
        total = one[0]["totalResults"] if one else 0
    received = len(whole) + skipped
    good = rows <= 1 and received == total
    print(
        f"{name}: asked for 1 row, got {rows}; total {total}, read {received}: "
        + ("OK" if good else "PROBLEM")
    )
    return good


def main() -> int:
    """Run.

    The top-level command keeps user-facing error handling here and
    delegates behavior to smaller helpers.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-key-file", required=True, type=Path)
    parser.add_argument("--expected-organization")
    parser.add_argument(
        "--organization-id",
        type=int,
        help="organization to check when the key reaches several (#1554)",
    )
    parser.add_argument("--send", action="store_true", help="execute read-only request")
    parser.add_argument(
        "--organization-fields",
        action="store_true",
        help=(
            "also count, on one page of Members and contact rows, which "
            "organization fields equal the organization (counts only)"
        ),
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help=(
            "also probe representative read-only family/member/ministry/offering "
            "endpoints"
        ),
    )
    args = parser.parse_args()

    print(f"ParishSoft API key file: {args.api_key_file}")
    print(f"Expected organization: {args.expected_organization or '(not checked)'}")
    if not args.send:
        print("Dry run only. Re-run with --send to call organizations/search.")
        return 0

    api_key = args.api_key_file.read_text(encoding="utf-8").strip()
    client = ParishSoftClient(
        ParishSoftConfig(
            api_key=api_key,
            # Every answer stays in memory: they hold personal data.
            cache_dir=Path("."),
            cache_enabled=False,
            expected_organization=args.expected_organization,
            organization_id=args.organization_id,
        )
    )
    org_id = client.validate_organization()
    print(f"ParishSoft organization validated: {org_id}")
    print(f"Organizations the key reaches: {client.organizations_reached}")
    if args.organization_fields:
        members = client.post_uncached(
            "members/search",
            {"organizationIDs": [org_id], "startRowIndex": 0, "maximumRows": 500},
        )
        contacts = client.post_uncached(
            "members/contact/list",
            {"organizationIDs": [org_id], "offset": 0, "limit": 500},
        )
        print("Members: " + organization_field_counts(members, org_id))
        print("Member contact rows: " + organization_field_counts(contacts, org_id))
    if args.deep:
        families = client.post(
            "families/search",
            {"organizationIDs": [org_id], "PageNumber": 1, "pageSize": 1},
        )
        members = client.post(
            "members/search",
            {"organizationIDs": [org_id], "startRowIndex": 1, "maximumRows": 1},
        )
        contactinfos = client.post(
            "members/contact/list",
            {"organizationIDs": [org_id], "Offset": 1, "Limit": 1},
        )
        family_groups = client.get("families/group/lookup/list")
        member_workgroups = client.get(
            "members/workgroup/lookup/list",
            {"PageNumber": 1, "PageSize": 1},
        )
        ministry_types = client.get(
            "ministry/type/list",
            {"PageNumber": 1, "PageSize": 1},
        )
        funds = client.get(f"offering/{org_id}/funds")
        print(
            "Deep probe counts: "
            f"families={count_items(families)}, members={count_items(members)}, "
            f"contactinfos={count_items(contactinfos)}, "
            f"family_groups={count_items(family_groups)}, "
            f"member_workgroups={count_items(member_workgroups)}, "
            f"ministry_types={count_items(ministry_types)}, funds={count_items(funds)}"
        )
        # Each whole list is read before the count of rows it skipped.
        skipped = client.other_organization_skipped
        whole = client.post_paginated(
            "families/search",
            {"organizationIDs": [org_id]},
            limit_name="pageSize",
            offset_name="PageNumber",
        )
        good = check_list("Families", families, whole, 0)
        whole = client.get_paginated("members/workgroup/lookup/list")
        good &= check_list(
            "Member WorkGroups",
            member_workgroups,
            whole,
            skipped.get("member_workgroups", 0),
        )
        whole = client.get_paginated("ministry/type/list")
        good &= check_list(
            "Ministry types", ministry_types, whole, skipped.get("ministry_types", 0)
        )
        return 0 if good else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
