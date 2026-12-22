"""The rule for a site's public DNS name (host-tooling spec, HT-R-010, #3655).

The rule is Sync's installer's (its host-tooling spec, B-12), which keeps
its own copy while its work is paused: tests/test_host_cosign_pins.py
holds the two equal. It judges a name's form alone and looks nothing up.
"""

import re

# Lowercase DNS labels, at least two, the last starting with a letter (so
# not an address, nor a bare name such as localhost), at most 253
# characters in all.
HOST = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
# Special-use top-level names (RFC 6761, 6762, 7686, 9476, ICANN's
# .internal), and arpa, the infrastructure domain (RFC 3172): no public
# certificate names them, so the site could not be reached over HTTPS.
SPECIAL_USE = frozenset(
    ("localhost", "local", "internal", "test", "example", "invalid")
    + ("onion", "alt", "arpa")
)
# The rule in words, for a refusal.
RULE = (
    "two labels or more, the last starting with a letter, and not a "
    "special-use name such as .local, .internal or .arpa"
)


def public(name):
    """Whether ``name``, lowercase, may be a site's public DNS name: of
    ``HOST``'s form and not a special-use name (``SPECIAL_USE``), judged by
    its last label alone, so ``test.example.org`` passes. A caller checks
    that a name is ASCII before it lowercases it, since lowercasing must
    not be what makes a name pass."""
    return bool(HOST.fullmatch(name)) and name.rpartition(".")[2] not in SPECIAL_USE
