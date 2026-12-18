"""Split a ParishSoft contribution-statement PDF into letters.

ParishSoft exports a parish's end-of-year contribution statements as one
"master" PDF: one letter per family, each one or more pages, each page with
a "Page X of Y" footer (docs/specs/statements/spec.md, "The master PDF").
From it, this module makes either or both outputs (``ALL_OUTPUTS``):

- the individual letters: one PDF per letter, in a folder, named from the
  envelope number and family name on the letter's first page;
- the double-sided PDF: the master PDF with a blank page after each letter
  that has an odd number of pages, so that printed double-sided every
  letter starts on a sheet of its own.

The window (``parishkit.statements.window``) is its only caller; nothing
here knows about Tk.
"""

import io
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import pdfplumber
from pypdf import PdfReader, PdfWriter

# The outputs that can be made.
INDIVIDUAL_LETTERS = "individual letters"
DOUBLE_SIDED_PDF = "double-sided PDF"
ALL_OUTPUTS = (INDIVIDUAL_LETTERS, DOUBLE_SIDED_PDF)

# Their names in the output folder: the individual letters' folder, and the
# end of the double-sided PDF's name (after the master PDF's own name).
INDIVIDUAL_LETTERS_DIR = "individual-letters"
DOUBLE_SIDED_SUFFIX = "-double-sided.pdf"

# The temporary folder a run makes its outputs in, inside the output folder
# (process_and_replace).
SCRATCH_PREFIX = ".new-results-"
# How long such a folder goes unchanged before a later run removes it as
# left by a run that was killed outright (a forced kill, a power cut,
# Windows' End task), which had no chance to remove it. A run writes to its
# folder every page, and takes minutes at most.
STALE_AFTER = 60 * 60

# The "Page X of Y" footer on each page of a letter.
FOOTER_RE = re.compile(r"Page\s+(\d+)\s+of\s+(\d+)")
# The line above the family's name on a letter's first page.
ENVELOPE_RE = re.compile(r"^(\d+)\s+Date Printed:")
# What a file name may not hold on Windows or macOS.
UNSAFE_RE = re.compile(r'[<>:"/\\|?*]')


class Results(NamedTuple):
    """What process_master_pdf() made."""

    # The number of letters found in the master PDF.
    letter_count: int
    # write_individual_letters()'s mapping; empty if the individual letters
    # were not made.
    family_mapping: dict


class ReplaceError(Exception):
    """The earlier outputs could not be replaced with the new ones."""


def extract_info(first_page_text):
    """Return a letter's (envelope number, family name) from the text of its
    first page; either is None when it cannot be found.

    The envelope number starts the line "<number> Date Printed: ...", and
    the family's name is the line after it.
    """
    lines = [line.strip() for line in (first_page_text or "").split("\n")]
    for number, line in enumerate(lines):
        match = ENVELOPE_RE.match(line)
        if match:
            name = lines[number + 1] if number + 1 < len(lines) else None
            return int(match.group(1)), name or None
    return None, None


def first_page_text(page):
    """The text of one page, as pdfplumber reads it.

    pdfplumber keeps the lines of a letter's address block in order where
    pypdf's own extraction may not, so the page is written to a one-page PDF
    in memory and read back with it.
    """
    writer = PdfWriter()
    writer.add_page(page)
    buffer = io.BytesIO()
    writer.write(buffer)
    buffer.seek(0)
    with pdfplumber.open(buffer) as pdf:
        return pdf.pages[0].extract_text()


def sanitize_filename(name):
    """name, safe for a file name: no unsafe characters, and underscores for
    spaces."""
    return UNSAFE_RE.sub("", name).replace(" ", "_")


def group_letter_pages(reader, on_page=None):
    """Group the pages of a master PDF (a PdfReader) into letters.

    A letter starts at "Page 1 of Y" and ends at "Page Y of Y". A page
    without a footer belongs to the letter before it; a letter whose last
    footer is missing (or misread) ends where the next one starts; pages
    before the first letter are skipped. Returns a list of letters, each a
    list of pages. If given, on_page() is called after each page is read.
    """
    letters = []
    current = []
    for page in reader.pages:
        match = FOOTER_RE.search(page.extract_text() or "")
        if match:
            number, total = int(match.group(1)), int(match.group(2))
            if number == 1:
                if current:
                    letters.append(current)
                current = [page]
            else:
                current.append(page)
            if number == total:
                letters.append(current)
                current = []
        elif current:
            current.append(page)
        if on_page:
            on_page()
    if current:
        letters.append(current)
    return letters


def letter_filename(envelope, name, index, counter=0):
    """The file name of a letter: "<envelope>_<name>.pdf", "<name>.pdf"
    without an envelope number, or "letter_unknown_<index>.pdf" without a
    name; counter, when not 0, is added before ".pdf" to make it unique."""
    if name:
        stem = sanitize_filename(name)
        if envelope:
            stem = f"{envelope}_{stem}"
    else:
        stem = f"letter_unknown_{index}"
    return f"{stem}_{counter}.pdf" if counter else f"{stem}.pdf"


def unique_path(folder, envelope, name, index):
    """The first letter_filename() path in folder that does not exist yet."""
    counter = 0
    while True:
        path = folder / letter_filename(envelope, name, index, counter)
        if not path.exists():
            return path
        counter += 1


def write_pages(pages, path):
    """Write pages (pypdf pages) to a new PDF at path."""
    writer = PdfWriter()
    for page in pages:
        writer.add_page(page)
    with open(path, "wb") as stream:
        writer.write(stream)


def write_individual_letters(letter_pages, output_folder, on_page=None):
    """Write each letter (from group_letter_pages()) as its own PDF in
    output_folder, named by letter_filename().

    Returns a dictionary mapping each envelope number to the letter's
    ``filename``, ``salutation`` (the family's name) and ``page_count``.
    If given, on_page() is called after each page is written.
    """
    folder = Path(output_folder)
    folder.mkdir(parents=True, exist_ok=True)
    family_mapping = {}
    for pages in letter_pages:
        envelope, name = extract_info(first_page_text(pages[0]))
        path = unique_path(folder, envelope, name, len(family_mapping))
        write_pages(pages, path)
        if envelope:
            family_mapping[envelope] = {
                "filename": path.name,
                "salutation": name,
                "page_count": len(pages),
            }
        if on_page:
            for _ in pages:
                on_page()
    return family_mapping


def write_even_page_pdf(letter_pages, output_pdf_path):
    """Write all the letters (from group_letter_pages()) to one PDF, with a
    blank page, the size of its last page, after each letter that has an odd
    number of pages."""
    writer = PdfWriter()
    for pages in letter_pages:
        for page in pages:
            writer.add_page(page)
        if len(pages) % 2 == 1:
            writer.add_blank_page(
                width=pages[-1].mediabox.width, height=pages[-1].mediabox.height
            )
    with open(output_pdf_path, "wb") as stream:
        writer.write(stream)


def process_master_pdf(
    input_pdf_path, output_dir, on_progress=None, outputs=ALL_OUTPUTS
):
    """Write the chosen outputs into output_dir, making it if need be (see
    output_path()). Both come from the same grouping of pages into letters,
    so they always agree.

    Returns a Results. If given, on_progress(done, total) is called as the
    work proceeds: each page is read once, then written once for the
    individual letters.
    """
    reader = PdfReader(input_pdf_path)
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    make_letters = INDIVIDUAL_LETTERS in outputs
    total = (1 + make_letters) * len(reader.pages)
    done = 0

    def on_page():
        """Count one page, and report the progress."""
        nonlocal done
        done += 1
        if on_progress:
            on_progress(done, total)

    letter_pages = group_letter_pages(reader, on_page)
    family_mapping = {}
    if make_letters:
        family_mapping = write_individual_letters(
            letter_pages,
            output_path(input_pdf_path, output_dir, INDIVIDUAL_LETTERS),
            on_page,
        )
    if DOUBLE_SIDED_PDF in outputs:
        write_even_page_pdf(
            letter_pages, output_path(input_pdf_path, output_dir, DOUBLE_SIDED_PDF)
        )
    # Pages before the first letter are never written.
    if on_progress and done < total:
        on_progress(total, total)
    return Results(len(letter_pages), family_mapping)


def process_and_replace(
    input_pdf_path, output_dir, on_progress=None, outputs=ALL_OUTPUTS
):
    """Like process_master_pdf(), but replace earlier outputs in output_dir
    only once the new ones are made, and only if the master PDF has letters:
    if it has none, or cannot be processed, the earlier outputs are kept.

    The new outputs are made in a temporary folder inside output_dir, so
    that moving them is quick and cannot fail for lack of room. Returns a
    Results; raises ReplaceError if the earlier outputs cannot be replaced.
    """
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    remove_stale_scratch(output_dir)
    scratch = tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=output_dir)
    try:
        results = process_master_pdf(input_pdf_path, scratch, on_progress, outputs)
        if results.letter_count:
            replace_outputs(input_pdf_path, scratch, output_dir, outputs)
        return results
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def remove_stale_scratch(output_dir, now=None):
    """Remove the temporary folders in output_dir that runs killed outright
    left: those unchanged for STALE_AFTER, as far down as they go. A folder
    that cannot be read or removed is left for the next run."""
    now = time.time() if now is None else now
    for path in Path(output_dir).glob(SCRATCH_PREFIX + "*"):
        try:
            if path.is_symlink() or not path.is_dir():
                continue
            if now - last_change(path) > STALE_AFTER:
                shutil.rmtree(path)
        except OSError:
            continue


def last_change(folder):
    """When anything in folder, or the folder itself, last changed."""
    times = [folder.stat().st_mtime]
    for parent, dirs, files in os.walk(folder):
        for name in (*dirs, *files):
            times.append((Path(parent) / name).lstat().st_mtime)
    return max(times)


def replace_outputs(input_pdf_path, new_dir, output_dir, outputs):
    """Replace the given outputs in output_dir with those in new_dir."""
    try:
        remove_outputs(input_pdf_path, output_dir, outputs)
        for new in output_paths(input_pdf_path, new_dir, outputs):
            new.rename(Path(output_dir) / new.name)
    except OSError as error:
        raise ReplaceError(f"Could not replace the earlier results: {error}") from error


def double_sided_name(input_pdf_path):
    """The double-sided PDF's name: "letters-double-sided.pdf" for
    "letters.pdf"."""
    return Path(input_pdf_path).stem + DOUBLE_SIDED_SUFFIX


def output_path(input_pdf_path, output_dir, output):
    """Where process_master_pdf() writes one output (of ALL_OUTPUTS) for
    input_pdf_path."""
    if output == INDIVIDUAL_LETTERS:
        return Path(output_dir) / INDIVIDUAL_LETTERS_DIR
    return Path(output_dir) / double_sided_name(input_pdf_path)


def output_paths(input_pdf_path, output_dir, outputs):
    """The paths of the given outputs, in the order of ALL_OUTPUTS."""
    return [
        output_path(input_pdf_path, output_dir, output)
        for output in ALL_OUTPUTS
        if output in outputs
    ]


def existing_outputs(input_pdf_path, output_dir, outputs=ALL_OUTPUTS):
    """The paths of the given outputs for input_pdf_path that already exist
    in output_dir."""
    return [
        path
        for path in output_paths(input_pdf_path, output_dir, outputs)
        if path.exists()
    ]


def is_an_output(input_pdf_path, output_dir, outputs=ALL_OUTPUTS):
    """Whether input_pdf_path is one of its own given outputs in output_dir,
    or inside one, which remove_outputs() would delete.

    This compares files, not names, so it allows for symbolic links and for
    file systems that ignore case.
    """
    path = Path(input_pdf_path).resolve()
    candidates = [path, *path.parents]
    return any(
        same_file(candidate, output)
        for output in output_paths(input_pdf_path, output_dir, outputs)
        for candidate in candidates
    )


def same_file(a, b):
    """Whether a and b both exist and are the same file."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def remove_outputs(input_pdf_path, output_dir, outputs=ALL_OUTPUTS):
    """Remove the given outputs of an earlier run for input_pdf_path from
    output_dir."""
    for path in existing_outputs(input_pdf_path, output_dir, outputs):
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
