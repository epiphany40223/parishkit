"""The one form in which two domains are compared."""

import unicodedata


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
