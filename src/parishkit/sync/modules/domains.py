"""Domains in modules' settings: how one is checked, and the one form in which
two are compared."""

import re
import unicodedata

# Two or more labels of letters, digits and dashes, in the form in which domains
# are compared. The last isn't a number, as in an IP address.
LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN = re.compile(rf"({LABEL}\.)+(?![0-9]+$){LABEL}")


def plain(domain: str) -> str:
    """``domain`` in lower case, and as mail servers write it if it has other
    letters: ``bücher.example`` is ``xn--bcher-kva.example``.

    One that has no such form comes back as it is, so it is nobody's. So does
    one with other forms of plain letters or dots, such as full-width ones: it
    is not the domain that it looks like.
    """
    domain = unicodedata.normalize("NFC", domain).lower()
    other = "\u3002" in domain or unicodedata.normalize("NFKC", domain) != domain
    if domain.isascii() or other:
        return domain
    try:
        return domain.encode("idna").decode("ascii")
    except UnicodeError:
        return domain


def domain(value: str) -> str:
    """One domain, in lower case, for a setting (``AfterValidator``). It is
    stored with the letters it was typed with, so that the person knows it
    again."""
    value = value.strip().lower()
    if "@" in value:
        raise ValueError("Enter only the part after the @, such as example.org.")
    form = plain(value)
    if len(form) > 253 or not DOMAIN.fullmatch(form):
        raise ValueError("Enter a domain, such as example.org.")
    return value


def once(domains: list[str]) -> list[str]:
    """Refuse a list that has a domain twice, however it is written."""
    if len(domains) != len(set(map(plain, domains))):
        raise ValueError("The same domain is listed twice.")
    return domains
