"""Email addresses that the Family form's page and the server both judge (#4292).

One list for ``test_family_email_check.py``, which reads the page's rule, and
``browser/test_family_email_check.py``, which types each address into the form.
"""

# The server takes these, so the page must.
TAKEN = (
    "bob@example.org",
    "Bob.Smith@Example.ORG",
    "bob+parish@example.org",
    "bob@mail.parish.example.co.uk",
    "o'brien@example.org",
    "o'brien-smith_2@my-parish.example",
    "!#$%&*+/=?^_`{|}~-@example.org",
    "b@x.co",
    "bob@1and1.com",
    "bob@example.photography",
    "bob@example.xn--vermgensberatung-pwb",
    "bob@xn--mnchen-3ya.de",
    "bob@m\u00fcnchen.de",
    "bob@\u4f8b\u3048.\u30c6\u30b9\u30c8",
    '"bob@home"@example.org',
    '"bob..smith"@example.org',
    "bob@[192.0.2.1]",
    "bob@localhost",
    f"{'b' * 64}@{'x' * 63}.org",
    # Several in the one field, and a stray separator, which counts for nothing.
    "bob@example.org, ann@example.org",
    "bob@example.org,",
    "bob@example.org;; ann@example.org",
)
# Copied with characters that nobody sees, at the start, in the middle and at the
# end: read as bob@example.org by both (#4365).
UNSEEN = (
    "\u200bbob@example.org",
    "bob@exam\u200bple.org",
    "bo\u200bb@example.org",
    "bob@example.org\u200b",
    "bob@example.org\ufeff",
    "\u202abob@example.org\u202c",
    "bob@example.org \u200b",
)
# The server refuses these, though a browser's own rule takes most, and the page
# says so before Submit.
REFUSED = (
    "bob",
    "bob@",
    "@example.org",
    "bob@gmail",
    "bob@gmailcom",
    "bob.@gmail.com",
    ".bob@gmail.com",
    "bob..smith@gmail.com",
    "bob@gmail.c",
    "bob@gmail..com",
    "bob@gmail.com.",
    "bob@-gmail.com",
    "bob@gmail-.com",
    "bob@gmail.123",
    "bob smith@gmail.com",
    "bob@gmail .com",
    "bob@@gmail.com",
    f"bob@{'x' * 64}.org",
    "jos\u00e9@example.org",
    ",",
    "; ,",
    "bob@example.org, bob@gmail",
)
