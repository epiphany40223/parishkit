"""Tests for starting the app (parishkit.statements.__main__), and its
self-test, run here in-process."""

import pytest

from parishkit.statements import __main__ as main

from .test_window import root  # noqa: F401 (a fixture)


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["app", "--self-test", "in.pdf", "out"], "out"),
        (["app"], None),
        (["app", "--self-test", "in.pdf"], None),
        (["app", "-psn_0_1234"], None),
    ],
)
def test_self_test_output(argv, expected):
    output = main.self_test_output(argv)
    assert (str(output) if output else None) == expected


def test_self_test_passes(root, letters_pdf, tmp_path):  # noqa: F811
    output = tmp_path / "out"
    with pytest.raises(SystemExit) as exited:
        main.self_test(letters_pdf, output)
    error = output / main.SELF_TEST_ERROR_FILE
    assert exited.value.code == 0, error.exists() and error.read_text()
    assert not (output / main.SELF_TEST_ERROR_FILE).exists()
    assert list((output / "individual-letters").glob("*.pdf"))


def test_self_test_fails_with_the_error_in_a_file(root, tmp_path):  # noqa: F811
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"this is not a PDF")
    output = tmp_path / "out"
    with pytest.raises(SystemExit) as exited:
        main.self_test(broken, output)
    assert exited.value.code == 1
    assert "Traceback" in (output / main.SELF_TEST_ERROR_FILE).read_text()
