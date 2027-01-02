"""The rules of ``pk-sync-ps-to-ggroup``, word for word, for
``test_groups_decide.py`` to compare Sync's with (#2220).

A copy, as nothing in Sync's run may load a command-line tool
(``test_ci_scope.py``). ``tests/test_sync_google_group.py`` fails when one of
these differs from the tool's. Never mend anything here: the copy goes when the
tool does.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from parishkit.config import ConfigError
from parishkit.parishsoft import (
    ParishSoftData,
    member_email_addresses,
    member_sync_email_addresses,
)

LEADER_ROLES = {"Chairperson", "Staff"}


@dataclass(frozen=True)
class StaticMember:
    """A group member listed directly in config rather than sourced from data.

    ``leader`` requests OWNER role; otherwise the member is added as MEMBER.
    """

    email: str
    leader: bool = False


@dataclass(frozen=True)
class Selector:
    """A rule for picking ParishSoft members into a group.

    ``type`` chooses the matching strategy (see ``selector_matches_member``).
    The remaining fields scope that strategy: ``ministry_prefix`` restricts to
    ministries whose name starts with the prefix, ``ministry_pattern`` further
    filters ministry names by regular expression, ``member_roles`` and
    ``leader_roles`` map ministry roles to plain members and owners, and
    ``staff_owner_domains`` promotes matched members to owner when their email
    domain is in the set. ``purpose`` is descriptive metadata only.
    """

    type: str
    ministry_prefix: str | None = None
    ministry_pattern: str | None = None
    member_roles: tuple[str, ...] = ()
    leader_roles: tuple[str, ...] = ()
    staff_owner_domains: tuple[str, ...] = ()
    purpose: str | None = None


@dataclass(frozen=True)
class GroupSync:
    """Resolved sync configuration for a single Google group.

    ``group`` is the group's email/key, ``notify`` lists addresses to email
    after changes, and the remaining fields describe the member sources
    (ministries, workgroups, static members, and selectors).
    """

    group: str
    notify: tuple[str, ...]
    ministries: tuple[str, ...] = ()
    workgroups: tuple[str, ...] = ()
    static_members: tuple[StaticMember, ...] = ()
    selectors: tuple[Selector, ...] = ()
    allow_empty: bool = False
    max_removals: int = 25
    max_removal_fraction: float = 0.5


@dataclass
class DesiredMember:
    """A member who should be in a group, accumulated across sources.

    ``names`` collects every display name seen for this address so the
    notification email can identify who triggered an add or role change.
    """

    email: str
    leader: bool
    names: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SyncAction:
    """One pending change to a Google group's membership.

    ``action`` is ``add``, ``change_role``, or ``delete``. ``role`` is the
    target role for adds and role changes; ``group_member_id`` identifies the
    existing member to update or remove; ``desired`` carries names for
    notifications.
    """

    action: str
    email: str
    role: str | None = None
    group_member_id: str | None = None
    desired: DesiredMember | None = None


def desired_members(
    data: ParishSoftData,
    group: GroupSync,
    google_mail_domains: frozenset[str] = frozenset(),
    *,
    leader_roles: frozenset[str] = frozenset(LEADER_ROLES),
    log: logging.Logger | None = None,
) -> list[DesiredMember]:
    """Build the desired Google group member set from data plus static members.

    Every plain email address of each matching ParishSoft member is desired
    (#2389), de-duplicated and merged by ``add_desired_member``; each one
    receives group mail. Leadership is decided per address, because
    ``staff_owner_domains`` looks at each address's own domain. Members
    without a usable address are skipped because Google membership is
    email-keyed; invalid fragments are reported through ``log``. Static
    members from config are added last. Returns the merged member list.
    """
    found: dict[str, DesiredMember] = {}
    for member in data.members.values():
        # Membership never depends on the address, so check it once before
        # looking at (and warning about) the member's addresses.
        is_member, _ = member_matches_group(member, group, leader_roles=leader_roles)
        if not is_member:
            continue
        name = member.get("py friendly name FL") or member_display_name(member)
        emails = member_sync_email_addresses(member, log)
        for email in emails:
            _, is_leader = member_matches_group(
                member,
                group,
                leader_roles=leader_roles,
                email=email,
            )
            add_desired_member(
                found,
                email,
                is_leader,
                name,
                google_mail_domains=google_mail_domains,
            )
    for static_member in group.static_members:
        add_desired_member(
            found,
            static_member.email,
            static_member.leader,
            None,
            google_mail_domains=google_mail_domains,
        )
    return list(found.values())


def member_matches_group(
    member: Mapping[str, Any],
    group: GroupSync,
    *,
    leader_roles: frozenset[str] = frozenset(LEADER_ROLES),
    email: str | None = None,
) -> tuple[bool, bool]:
    """Return ``(is_member, is_leader)`` for a member against all group sources.

    A member qualifies if any of the group's ministries, workgroups, or
    selectors matches; leadership in any source promotes them to leader. The
    results are OR-combined across every source. ``email`` is the address
    being added; only ``staff_owner_domains`` leadership depends on it.
    """
    is_member = False
    is_leader = False
    ministry_member, ministry_leader = member_in_ministries(
        member,
        group.ministries,
        leader_roles=leader_roles,
    )
    workgroup_member, workgroup_leader = member_in_workgroups(member, group.workgroups)
    is_member = ministry_member or workgroup_member
    is_leader = ministry_leader or workgroup_leader
    for selector in group.selectors:
        selector_member, selector_leader = selector_matches_member(
            member,
            selector,
            configured_leader_roles=leader_roles,
            email=email,
        )
        is_member = is_member or selector_member
        is_leader = is_leader or selector_leader
    # A leader is always a member, even if only a leader-only source matched.
    if is_leader:
        is_member = True
    return is_member, is_leader


def compute_actions(
    desired: Sequence[DesiredMember],
    group_members: Sequence[dict[str, Any]],
    google_mail_domains: frozenset[str],
    *,
    find_member: Callable[[str], Mapping[str, Any] | None] | None = None,
) -> list[SyncAction]:
    """Diff desired members against current members into a list of actions.

    Emails are matched with domain-aware normalization (``compare_email``), so
    Gmail-style dotting/aliasing does not cause spurious churn. Google lists a
    member under one canonical address, so an address on the same Google
    account as a current member never matches by text. ``find_member`` (a
    live ``members.get`` lookup, ``None`` in pure tests) resolves each desired
    address that did not match by text; when Google returns a current member,
    the address counts as matched to it (#2389). Produces:

    - ``add`` for desired members with no current match,
    - ``change_role`` when a matched member's role differs from desired; when
      several desired addresses resolve to one member, any leader address
      makes it an owner,
    - ``delete`` for current members no desired member matched.

    Returning plain action objects keeps decision making separate from Google
    API writes, which makes dry runs and tests deterministic.
    """
    # Pass 1: resolve each desired address to a current member index (or None).
    resolved = [
        _match_group_member(item, group_members, google_mail_domains, find_member)
        for item in desired
    ]
    by_index: dict[int, list[DesiredMember]] = {}
    for item, index in zip(desired, resolved, strict=True):
        if index is not None:
            by_index.setdefault(index, []).append(item)

    # Pass 2: emit adds and role changes in desired order, one role decision
    # per matched current member.
    actions: list[SyncAction] = []
    decided: set[int] = set()
    for desired_member, match_index in zip(desired, resolved, strict=True):
        if match_index is None:
            actions.append(
                SyncAction(
                    action="add",
                    email=desired_member.email,
                    role="OWNER" if desired_member.leader else "MEMBER",
                    desired=desired_member,
                )
            )
            continue
        if match_index in decided:
            continue
        decided.add(match_index)
        matches = by_index[match_index]
        desired_role = "OWNER" if any(item.leader for item in matches) else "MEMBER"
        group_member = group_members[match_index]
        current_role = str(group_member.get("role", "")).upper()
        if current_role != desired_role:
            actions.append(
                SyncAction(
                    action="change_role",
                    email=desired_member.email,
                    role=desired_role,
                    group_member_id=str(
                        group_member.get("id") or group_member["email"]
                    ),
                    desired=_merged_desired(matches),
                )
            )
    for index, group_member in enumerate(group_members):
        if index not in by_index:
            actions.append(
                SyncAction(
                    action="delete",
                    email=str(group_member["email"]),
                    group_member_id=str(
                        group_member.get("id") or group_member["email"]
                    ),
                )
            )
    return actions


def _match_group_member(
    desired_member: DesiredMember,
    group_members: Sequence[Mapping[str, Any]],
    google_mail_domains: frozenset[str],
    find_member: Callable[[str], Mapping[str, Any] | None] | None,
) -> int | None:
    """Return the index of the current member a desired address belongs to.

    Tries a normalized text match first. Otherwise asks ``find_member`` which
    member Google resolves the address to and matches that member by its
    unique id or canonical email. Returns ``None`` when the address is not in
    the group.
    """
    index = _member_index_by_email(
        desired_member.email, group_members, google_mail_domains
    )
    if index is not None or find_member is None:
        return index
    found = find_member(desired_member.email)
    if not found:
        return None
    found_id = str(found.get("id") or "")
    for index, group_member in enumerate(group_members):
        if found_id and str(group_member.get("id") or "") == found_id:
            return index
    return _member_index_by_email(
        str(found.get("email") or ""), group_members, google_mail_domains
    )


def _member_index_by_email(
    email: str,
    group_members: Sequence[Mapping[str, Any]],
    google_mail_domains: frozenset[str],
) -> int | None:
    """Return the index of the current member whose email matches, or None."""
    if not email:
        return None
    return next(
        (
            index
            for index, group_member in enumerate(group_members)
            if compare_email(email, str(group_member["email"]), google_mail_domains)
        ),
        None,
    )


def _merged_desired(matches: Sequence[DesiredMember]) -> DesiredMember:
    """Combine the desired addresses resolved to one member for notifications."""
    if len(matches) == 1:
        return matches[0]
    names: list[str] = []
    for item in matches:
        for name in item.names:
            if name not in names:
                names.append(name)
    return DesiredMember(
        email=matches[0].email,
        leader=any(item.leader for item in matches),
        names=names,
    )


def add_desired_member(
    found: dict[str, DesiredMember],
    email: str,
    leader: bool,
    name: str | None,
    *,
    google_mail_domains: frozenset[str] = frozenset(),
) -> None:
    """Insert or merge a desired member into ``found`` keyed by comparable email.

    If the email is already present, leadership is OR-ed in (any leader source
    wins) and the name, if given and not already listed, is appended to that
    member's name list rather than overwriting. Otherwise a new
    ``DesiredMember`` is created.
    """
    display_email = email.lower()
    normalized = normalize_email(display_email, google_mail_domains)
    existing = found.get(normalized)
    if existing:
        existing.leader = existing.leader or leader
        if name and name not in existing.names:
            existing.names.append(name)
    else:
        found[normalized] = DesiredMember(
            email=display_email,
            leader=leader,
            names=[name] if name else [],
        )


def member_in_ministries(
    member: Mapping[str, Any],
    ministries: Sequence[str],
    *,
    leader_roles: frozenset[str] = frozenset(LEADER_ROLES),
) -> tuple[bool, bool]:
    """Return whether a member belongs to selected ministries."""
    found = False
    leader = False
    configured = set(ministries)
    for ministry in member.get("py ministries", {}).values():
        if ministry.get("name") in configured:
            found = True
            leader = leader or is_ministry_leader(ministry, leader_roles)
    return found, leader


def member_in_workgroups(
    member: Mapping[str, Any],
    workgroups: Sequence[str],
) -> tuple[bool, bool]:
    """Return whether a member belongs to selected workgroups."""
    found = False
    leader = False
    member_workgroups = member.get("py workgroups", {})
    for workgroup in workgroups:
        if workgroup in member_workgroups:
            found = True
        # Leadership is encoded as a sibling workgroup named "<name> Ldr" or
        # "<name> Leader"; either spelling marks the member as a leader.
        if (
            f"{workgroup} Ldr" in member_workgroups
            or f"{workgroup} Leader" in member_workgroups
        ):
            found = True
            leader = True
    return found, leader


def selector_matches_member(
    member: Mapping[str, Any],
    selector: Selector,
    *,
    configured_leader_roles: frozenset[str] = frozenset(LEADER_ROLES),
    email: str | None = None,
) -> tuple[bool, bool]:
    """Return ``(is_member, is_leader)`` for a member against one selector.

    Supports three selector types:

    - ``all_ministry_chairs``: any matching ministry leader matches; promoted to
      leader only when the domain of ``email`` (the address being added;
      default: the member's first address) is in ``staff_owner_domains``.
    - ``ministry_chair``: a ministry leader whose ministry name starts with
      ``ministry_prefix`` matches as both member and leader.
    - ``ministry_role``: members of ministries matching ``ministry_prefix``
      whose role is in ``member_roles`` (member) or ``leader_roles`` (leader).

    Raises ``ConfigError`` for an unknown selector type.
    """
    if selector.type == "all_ministry_chairs":
        for ministry in member.get("py ministries", {}).values():
            if is_ministry_leader(
                ministry,
                configured_leader_roles,
            ) and ministry_matches_selector(ministry, selector):
                if email is None:
                    emails = member_email_addresses(member)
                    email = emails[0] if emails else ""
                domain = email.rsplit("@", 1)[-1] if "@" in email else ""
                return True, domain in selector.staff_owner_domains
        return False, False
    if selector.type == "ministry_chair":
        for ministry in member.get("py ministries", {}).values():
            if is_ministry_leader(
                ministry,
                configured_leader_roles,
            ) and ministry_matches_selector(ministry, selector):
                return True, True
        return False, False
    if selector.type == "ministry_role":
        is_member = False
        is_leader = False
        member_roles = set(selector.member_roles)
        selector_leader_roles = set(selector.leader_roles)
        for ministry in member.get("py ministries", {}).values():
            if not ministry_matches_selector(ministry, selector):
                continue
            role = ministry.get("role")
            if role in member_roles or role in selector_leader_roles:
                is_member = True
                is_leader = (
                    is_leader
                    or role in selector_leader_roles
                    or is_ministry_leader(ministry, configured_leader_roles)
                )
        return is_member, is_leader
    raise ConfigError(f"unknown sync selector type: {selector.type}")


def ministry_matches_selector(
    ministry: Mapping[str, Any],
    selector: Selector,
) -> bool:
    """Return whether a ministry name satisfies a selector's name filters."""
    ministry_name = str(ministry.get("name", ""))
    return ministry_name_matches_selector(ministry_name, selector)


def ministry_name_matches_selector(ministry_name: str, selector: Selector) -> bool:
    """Return whether a ministry name satisfies a selector's name filters."""
    if not ministry_name.startswith(selector.ministry_prefix or ""):
        return False
    return not (
        selector.ministry_pattern is not None
        and re.search(
            selector.ministry_pattern,
            ministry_name,
        )
        is None
    )


def is_ministry_leader(
    ministry: Mapping[str, Any],
    leader_roles: frozenset[str] = frozenset(LEADER_ROLES),
) -> bool:
    """Return True if the ministry role is one of the configured leader roles."""
    return ministry.get("role") in leader_roles


def normalize_email(email: str, google_mail_domains: frozenset[str]) -> str:
    """Normalize an email address for equality comparison.

    Always lowercases. For configured Google-hosted domains, strips any
    ``+tag`` suffix because Google Workspace aliases commonly treat plus-tags
    as equivalent. Dot removal is limited to consumer Gmail domains, because
    Workspace domains can have distinct dotted local parts.
    """
    if "@" not in email:
        return email.lower()
    local, domain = email.lower().split("@", 1)
    if domain not in google_mail_domains:
        return f"{local}@{domain}"
    local = local.split("+", 1)[0]
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.replace(".", "")
    return f"{local}@{domain}"


def compare_email(left: str, right: str, google_mail_domains: frozenset[str]) -> bool:
    """Compare two email addresses after normalization."""
    return normalize_email(left, google_mail_domains) == normalize_email(
        right,
        google_mail_domains,
    )


def member_display_name(member: Mapping[str, Any]) -> str:
    """Return the member's "First Last" name, trimmed of missing-part spacing."""
    return f"{member.get('firstName', '')} {member.get('lastName', '')}".strip()
