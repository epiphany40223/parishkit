"""How the sidebar's foot names the signed-in person (#2663, #2678).

The Administrator's decision of 2026-12-05: "Last, First MI." with the
middle name's initial and a period, "Last, First" with no middle name, and
the email address with no Name. A user record holds one free-text Name (in
the Users page's "Last, First" form), so ``account_name`` takes the parts
from it; ``initial`` gives the middle initial and the avatar's letter, one
character as a reader sees it even when it is several code points.
"""

import pytest

from parishkit.stewardship.accounts.actor_names import (
    account_name,
    first_grapheme,
    initial,
)

EMAIL = "pat@example.org"


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        # The decision's two named forms.
        ("Smith, Ann Marie", "Smith, Ann M."),
        ("Smith, Ann", "Smith, Ann"),
        # A middle initial typed already keeps one period.
        ("Smith, Ann M.", "Smith, Ann M."),
        ("Smith, Ann M", "Smith, Ann M."),
        # Only the first middle name's initial; later words are left out.
        ("Smith, Ann Marie Louise", "Smith, Ann M."),
        # A suffix after a second comma is left out.
        ("Smith, John, Jr.", "Smith, John"),
        ("Smith, John Paul, Jr.", "Smith, John P."),
        # Spacing is tidied; a lower-case middle name's initial is a capital.
        ("  Smith ,  Ann   Marie ", "Smith, Ann M."),
        ("smith, ann marie", "smith, ann M."),
        # Partial names keep what they have.
        ("Smith,", "Smith"),
        (", Ann", "Ann"),
        (", Ann Marie", "Ann M."),
        # With no comma the surname can't be told apart: shown as entered.
        ("Ann", "Ann"),
        ("Parish   Office", "Parish Office"),
        ("Van der Berg", "Van der Berg"),
    ],
)
def test_a_name_reads_last_first_and_middle_initial(name, shown):
    """ "Last, First MI.", or what a partial Name has of it."""
    assert account_name(name, EMAIL) == shown


@pytest.mark.parametrize("name", [None, "", "   ", ",", " , "])
def test_no_name_shows_the_email_address(name):
    """No Name, or one with no words, shows the address instead."""
    assert account_name(name, EMAIL) == EMAIL


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("Núñez, José Ángel", "Núñez, José Á."),
        ("Müller, Jürgen Özil", "Müller, Jürgen Ö."),
        ("Иванов, Иван Петрович", "Иванов, Иван П."),
        ("Παπαδόπουλος, Γιώργος ελένη", "Παπαδόπουλος, Γιώργος Ε."),
        ("王, 小明", "王, 小明"),
        ("Nguyễn, Văn Đức", "Nguyễn, Văn Đ."),
        # A decomposed accent composes into the one initial letter.
        ("Diaz, Jose A\N{COMBINING ACUTE ACCENT}ngel", "Diaz, Jose Á."),
    ],
)
def test_non_ascii_names(name, shown):
    """Accented, Cyrillic, Greek and CJK names keep their letters."""
    assert account_name(name, EMAIL) == shown


@pytest.mark.parametrize(
    ("text", "first"),
    [
        ("Ann", "A"),
        ("", ""),
        # Composed first (NFC): one code point.
        ("A\N{COMBINING ACUTE ACCENT}ngel", "Á"),
        # No composed form: the letter keeps its mark.
        ("Q\N{COMBINING ACUTE ACCENT}uinn", "Q\N{COMBINING ACUTE ACCENT}"),
        # Emoji: a skin-tone modifier, a joined sequence and a flag.
        (
            "\N{THUMBS UP SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4}x",
            "\N{THUMBS UP SIGN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4}",
        ),
        (
            "\N{WOMAN}\N{ZERO WIDTH JOINER}\N{PERSONAL COMPUTER}x",
            "\N{WOMAN}\N{ZERO WIDTH JOINER}\N{PERSONAL COMPUTER}",
        ),
        ("\U0001f1fa\U0001f1f8x", "\U0001f1fa\U0001f1f8"),
        # A flag written with tag characters (Scotland's).
        ("\U0001f3f4\U000e0067\U000e007fx", "\U0001f3f4\U000e0067\U000e007f"),
        (
            "\N{BLACK HEART SUIT}\N{VARIATION SELECTOR-16}x",
            "\N{BLACK HEART SUIT}\N{VARIATION SELECTOR-16}",
        ),
        # Leading punctuation gives way to the name's first letter.
        ('"Bud"', "B"),
        ("(Ann)", "A"),
        ("-", "-"),
    ],
)
def test_the_first_character_is_one_a_reader_sees(text, first):
    """``first_grapheme`` keeps what attaches to the first code point."""
    assert first_grapheme(text) == first


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("marie", "M"),
        ("ángel", "Á"),
        ("pat@example.org", "P"),
        # Capitals that would be two letters keep the original one.
        ("ßabine", "ß"),
        ("\N{LATIN SMALL LIGATURE FI}ona", "\N{LATIN SMALL LIGATURE FI}"),
        ("e\N{COMBINING CARON}va", "Ě"),
        ("x\N{COMBINING CARON}a", "X\N{COMBINING CARON}"),
    ],
)
def test_an_initial_is_a_capital_when_that_keeps_it_one_character(text, shown):
    """``initial`` capitalizes unless the capital would change its length."""
    assert initial(text) == shown
