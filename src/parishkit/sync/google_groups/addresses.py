"""Which email addresses a person has, and when two of them are the same one."""

from collections.abc import Collection, Mapping
from typing import Any, NamedTuple

from parishkit.parishsoft import is_plain_email_address, member_email_addresses
from parishkit.sync.modules.domains import plain

# Where Google ignores dots before the @ too. In a parish's own domain they count.
DOTLESS = {"gmail.com", "googlemail.com"}


class Addresses(NamedTuple):
    """A person's addresses in lower case, and how many entries of their
    record are no address, such as two with a comma between them."""

    good: list[str]
    unreadable: int


def of(member: Mapping[str, Any]) -> Addresses:
    """Every address of a ParishSoft member counts, not only the first."""
    every = member_email_addresses(member)
    good = [address for address in every if is_plain_email_address(address)]
    return Addresses(good, len(every) - len(good))


def comparable(address: str, mail_domains: Collection[str]) -> str:
    """The form in which two addresses are compared, here and never sent.

    At one of ``mail_domains``, which Google serves, ``+`` and what follows it
    don't count: pat+choir@ is pat@. They are in ``plain`` form.
    """
    local, at, domain = address.lower().partition("@")
    if not at or domain not in mail_domains:
        return f"{local}{at}{domain}"
    local = local.partition("+")[0]
    if domain in DOTLESS:
        local = local.replace(".", "")
    return f"{local}@{domain}"


def domain_of(address: str) -> str:
    """The part after the last @ in the form in which domains are compared, or
    "" when there is none."""
    return plain(address.rpartition("@")[2]) if "@" in address else ""
