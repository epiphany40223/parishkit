"""Tests for splitting a master PDF into letters (parishkit.statements.pdf)."""

import os
import time

import pytest
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from parishkit.statements import pdf as letters

from .sample_pdf import (
    LETTERS,
    draw_letter,
    expected_filename,
    write_pdf_without_footers,
    write_sample_pdf,
)


def double_sided(pdf, folder):
    """Where the double-sided PDF for pdf goes, in folder."""
    return folder / f"{pdf.stem}-double-sided.pdf"


def test_process_master_pdf_writes_both_outputs(letters_pdf, tmp_path):
    results = letters.process_master_pdf(letters_pdf, tmp_path)

    assert results.letter_count == len(LETTERS)
    assert sorted(results.family_mapping) == [env for env, _, _ in LETTERS]
    letters_dir = tmp_path / letters.INDIVIDUAL_LETTERS_DIR
    assert {p.name for p in letters_dir.iterdir()} == {
        expected_filename(env, name) for env, name, _ in LETTERS
    }
    even = PdfReader(tmp_path / "master-double-sided.pdf")
    assert len(even.pages) == sum(n + n % 2 for _, _, n in LETTERS)


def test_process_master_pdf_reports_progress(letters_pdf, tmp_path):
    calls = []
    letters.process_master_pdf(
        letters_pdf, tmp_path, lambda done, total: calls.append((done, total))
    )

    total = 2 * sum(n for _, _, n in LETTERS)
    assert calls == [(done, total) for done in range(1, total + 1)]


@pytest.mark.parametrize("output", letters.ALL_OUTPUTS)
def test_process_master_pdf_writes_one_output(letters_pdf, tmp_path, output):
    calls = []
    results = letters.process_master_pdf(
        letters_pdf,
        tmp_path,
        lambda done, total: calls.append((done, total)),
        outputs=(output,),
    )

    assert letters.existing_outputs(letters_pdf, tmp_path) == [
        letters.output_path(letters_pdf, tmp_path, output)
    ]
    assert results.letter_count == len(LETTERS)
    making_letters = output == letters.INDIVIDUAL_LETTERS
    assert bool(results.family_mapping) == making_letters
    # The pages are only written again for the individual letters
    pages = sum(n for _, _, n in LETTERS)
    assert calls[-1] == ((1 + making_letters) * pages,) * 2


@pytest.mark.parametrize("output", letters.ALL_OUTPUTS)
def test_process_master_pdf_makes_the_folder(letters_pdf, tmp_path, output):
    folder = tmp_path / "new" / "folder"
    letters.process_master_pdf(letters_pdf, folder, outputs=(output,))

    assert letters.existing_outputs(letters_pdf, folder) == [
        letters.output_path(letters_pdf, folder, output)
    ]


@pytest.mark.parametrize(
    "name, expected",
    [
        ("master.pdf", "master-double-sided.pdf"),
        ("Letters 2026.PDF", "Letters 2026-double-sided.pdf"),
        ("a.b.pdf", "a.b-double-sided.pdf"),
    ],
)
def test_double_sided_name(tmp_path, name, expected):
    assert letters.double_sided_name(tmp_path / name) == expected
    assert (
        letters.output_path(tmp_path / name, tmp_path / "out", letters.DOUBLE_SIDED_PDF)
        == tmp_path / "out" / expected
    )


def test_existing_and_remove_outputs(letters_pdf, tmp_path):
    assert letters.existing_outputs(letters_pdf, tmp_path) == []

    letters.process_master_pdf(letters_pdf, tmp_path)
    other = tmp_path / "keep-me.txt"
    other.write_text("not ours")
    assert letters.existing_outputs(letters_pdf, tmp_path) == [
        tmp_path / letters.INDIVIDUAL_LETTERS_DIR,
        double_sided(letters_pdf, tmp_path),
    ]

    letters.remove_outputs(letters_pdf, tmp_path)
    assert letters.existing_outputs(letters_pdf, tmp_path) == []
    assert other.read_text() == "not ours"


def test_existing_and_remove_some_outputs(letters_pdf, tmp_path):
    letters.process_master_pdf(letters_pdf, tmp_path)
    even = double_sided(letters_pdf, tmp_path)
    letters_dir = tmp_path / letters.INDIVIDUAL_LETTERS_DIR
    only_even = (letters.DOUBLE_SIDED_PDF,)

    assert letters.existing_outputs(letters_pdf, tmp_path, only_even) == [even]
    letters.remove_outputs(letters_pdf, tmp_path, only_even)
    assert letters.existing_outputs(letters_pdf, tmp_path) == [letters_dir]


def test_double_sided_pdfs_of_other_inputs_are_kept(letters_pdf, tmp_path):
    other_pdf = tmp_path / "other.pdf"
    other_pdf.write_bytes(letters_pdf.read_bytes())
    letters.process_master_pdf(other_pdf, tmp_path, outputs=(letters.DOUBLE_SIDED_PDF,))

    assert letters.existing_outputs(letters_pdf, tmp_path) == []
    letters.remove_outputs(letters_pdf, tmp_path)
    assert double_sided(other_pdf, tmp_path).exists()


def test_incomplete_letter_is_in_both_outputs(tmp_path):
    # The middle letter's footers say "of 3", but its third page is
    # missing, so it ends where the next letter starts
    master = tmp_path / "master.pdf"
    write_sample_pdf(
        master,
        [(1001, "John Doe", 1), (2001, "Short Family", 2, 3), (1002, "Jane Smith", 2)],
    )
    output = tmp_path / "out"

    results = letters.process_master_pdf(master, output)

    assert results.letter_count == 3
    assert sorted(results.family_mapping) == [1001, 1002, 2001]
    short = (
        output
        / letters.INDIVIDUAL_LETTERS_DIR
        / expected_filename(2001, "Short Family")
    )
    assert len(PdfReader(short).pages) == 2
    # 1 + a blank, 2, and 2
    even = PdfReader(double_sided(master, output))
    assert len(even.pages) == 6


def test_pdf_without_footers_has_no_letters(tmp_path):
    pdf = tmp_path / "not-letters.pdf"
    write_pdf_without_footers(pdf)

    calls = []
    results = letters.process_master_pdf(
        pdf, tmp_path / "out", lambda done, total: calls.append((done, total))
    )

    assert results == (0, {})
    letters_dir = tmp_path / "out" / letters.INDIVIDUAL_LETTERS_DIR
    assert list(letters_dir.iterdir()) == []
    assert len(PdfReader(double_sided(pdf, tmp_path / "out")).pages) == 0
    # The progress still reaches the end
    assert calls[-1] == (6, 6)


def test_pages_before_the_first_letter_are_skipped(tmp_path):
    master = tmp_path / "master.pdf"
    pdf = canvas.Canvas(str(master), pagesize=letter)
    pdf.drawString(72, 700, "A cover page, with no footer")
    pdf.showPage()
    draw_letter(pdf, 1001, "John Doe", 2)
    pdf.save()

    groups = letters.group_letter_pages(PdfReader(master))
    assert [len(pages) for pages in groups] == [2]


def letter_in(folder):
    return (
        folder
        / letters.INDIVIDUAL_LETTERS_DIR
        / expected_filename(1001, "John and Mary Doe")
    )


def test_is_an_output(letters_pdf, tmp_path):
    letters.process_master_pdf(letters_pdf, tmp_path)
    path = letter_in(tmp_path)

    assert letters.is_an_output(path, tmp_path)
    # Not an output of a different folder
    assert not letters.is_an_output(path, tmp_path / "elsewhere")
    # Nor of the double-sided PDF alone
    assert not letters.is_an_output(path, tmp_path, (letters.DOUBLE_SIDED_PDF,))


def test_is_an_output_through_a_link(letters_pdf, tmp_path):
    # A link named "link.pdf", to the double-sided PDF that "link.pdf"
    # would make
    link = tmp_path / "link.pdf"
    target = double_sided(link, tmp_path)
    target.write_bytes(letters_pdf.read_bytes())
    link.symlink_to(target)

    assert letters.is_an_output(link, tmp_path)


def test_is_not_an_output(letters_pdf, tmp_path):
    # Before any outputs exist, and next to them afterwards
    assert not letters.is_an_output(letters_pdf, letters_pdf.parent)
    letters.process_master_pdf(letters_pdf, letters_pdf.parent)
    assert not letters.is_an_output(letters_pdf, letters_pdf.parent)
    # An earlier double-sided PDF makes a double-sided PDF of its own
    even = double_sided(letters_pdf, letters_pdf.parent)
    assert not letters.is_an_output(even, letters_pdf.parent)


def snapshot(folder):
    """Each file in folder, and its contents."""
    return {
        path: path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()
    }


def test_process_and_replace_replaces(letters_pdf, tmp_path):
    letters.process_master_pdf(letters_pdf, tmp_path)
    stale = tmp_path / letters.INDIVIDUAL_LETTERS_DIR / "stale.pdf"
    stale.write_bytes(b"from an earlier run")

    results = letters.process_and_replace(letters_pdf, tmp_path)

    assert results.letter_count == len(LETTERS)
    assert not stale.exists()
    letters_dir = tmp_path / letters.INDIVIDUAL_LETTERS_DIR
    assert len(list(letters_dir.iterdir())) == len(LETTERS)
    assert double_sided(letters_pdf, tmp_path).exists()
    assert list(tmp_path.glob(".new-results-*")) == []


def test_process_and_replace_makes_only_the_chosen(letters_pdf, tmp_path):
    letters.process_and_replace(
        letters_pdf, tmp_path / "out", outputs=(letters.DOUBLE_SIDED_PDF,)
    )

    assert list((tmp_path / "out").iterdir()) == [
        double_sided(letters_pdf, tmp_path / "out")
    ]


@pytest.mark.parametrize("bad", ["no letters", "not a PDF"])
def test_process_and_replace_keeps_on_failure(letters_pdf, tmp_path, bad):
    letters.process_master_pdf(letters_pdf, tmp_path)
    pdf = tmp_path / "master.pdf"
    if bad == "no letters":
        write_pdf_without_footers(pdf)
    else:
        pdf.write_bytes(b"this is not a PDF")
    before = snapshot(tmp_path)

    if bad == "no letters":
        assert letters.process_and_replace(pdf, tmp_path) == (0, {})
    else:
        with pytest.raises(PdfReadError):
            letters.process_and_replace(pdf, tmp_path)

    assert snapshot(tmp_path) == before


def test_process_and_replace_reports_replace_errors(letters_pdf, tmp_path, monkeypatch):
    def rename(self, target):
        raise OSError("the folder is in use")

    monkeypatch.setattr(letters.Path, "rename", rename)
    with pytest.raises(letters.ReplaceError, match="Could not replace.*in use"):
        letters.process_and_replace(letters_pdf, tmp_path)
    assert list(tmp_path.glob(".new-results-*")) == []


class Stop(Exception):
    """A stand-in for the window's request to stop."""


def test_a_stopped_run_keeps_the_earlier_results_and_cleans_up(letters_pdf, tmp_path):
    """Stopped from on_progress, as the window does: the earlier results
    are kept whole, and the temporary folder is removed."""
    letters.process_master_pdf(letters_pdf, tmp_path)
    before = sorted(path.name for path in tmp_path.rglob("*"))

    def stop(done, total):
        if done == 2:
            raise Stop

    with pytest.raises(Stop):
        letters.process_and_replace(letters_pdf, tmp_path, stop)
    assert sorted(path.name for path in tmp_path.rglob("*")) == before
    assert not list(tmp_path.glob(".new-results-*"))


def make_scratch(output_dir, name, age):
    """A temporary folder with a partial result, last changed age seconds
    ago."""
    folder = output_dir / (letters.SCRATCH_PREFIX + name)
    (folder / letters.INDIVIDUAL_LETTERS_DIR).mkdir(parents=True)
    partial = folder / letters.INDIVIDUAL_LETTERS_DIR / "partial.pdf"
    partial.write_bytes(b"partial")
    when = time.time() - age
    for path in (partial, partial.parent, folder):
        os.utime(path, (when, when))
    return folder


def test_a_killed_runs_temporary_folder_is_removed_by_the_next_run(
    letters_pdf, tmp_path
):
    """A run killed outright leaves its temporary folder; the next run in
    that folder removes it, once it has gone STALE_AFTER unchanged."""
    stale = make_scratch(tmp_path, "killed", letters.STALE_AFTER + 60)
    letters.process_and_replace(letters_pdf, tmp_path)
    assert not stale.exists()
    assert not list(tmp_path.glob(letters.SCRATCH_PREFIX + "*"))


def test_a_recent_temporary_folder_is_kept(tmp_path):
    """Perhaps another run's, still going."""
    recent = make_scratch(tmp_path, "running", 60)
    # Changed deep inside recently, though the folder itself is old.
    old = time.time() - letters.STALE_AFTER - 60
    os.utime(recent, (old, old))
    letters.remove_stale_scratch(tmp_path)
    assert recent.exists()


def test_only_temporary_folders_are_removed(tmp_path):
    """Not a file of that name, nor a link to a folder elsewhere."""
    old = time.time() - letters.STALE_AFTER - 60
    named = tmp_path / (letters.SCRATCH_PREFIX + "file")
    named.write_bytes(b"x")
    os.utime(named, (old, old))
    elsewhere = make_scratch(tmp_path / "elsewhere", "target", letters.STALE_AFTER + 60)
    link = tmp_path / (letters.SCRATCH_PREFIX + "link")
    link.symlink_to(elsewhere, target_is_directory=True)
    letters.remove_stale_scratch(tmp_path)
    assert named.exists()
    assert elsewhere.exists()
