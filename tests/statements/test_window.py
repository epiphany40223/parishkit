"""Tests for the Statements window (parishkit.statements.window), with its
dialogs replaced. They need Tkinter and a display: without them they are
skipped, unless STATEMENTS_REQUIRE_GUI is 1, as Statements' workflow sets
it."""

import os
import shutil
import signal
import threading
import time
import types
from pathlib import Path

import pytest

from parishkit.statements import pdf as letters

from .sample_pdf import write_pdf_without_footers

try:
    import tkinter as tk

    from parishkit.statements import window as desktop_app
except ImportError as e:
    desktop_app = None
    IMPORT_ERROR = e

LETTER_COUNT = 5
# Only test_work_runs_in_a_thread waits for a real background thread.
# Processing the sample PDF takes about a second; this bound only
# stops a hung thread from hanging the whole test run (e.g., on a
# slow CI runner)
THREAD_TIMEOUT = 60


def gui_unavailable(reason):
    if os.environ.get("STATEMENTS_REQUIRE_GUI") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture
def root():
    if desktop_app is None:
        gui_unavailable(f"Cannot import the desktop app: {IMPORT_ERROR}")
    try:
        root = tk.Tk()
    except tk.TclError as e:
        gui_unavailable(f"No display: {e}")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def dialogs(monkeypatch):
    """Record the app's dialogs; answer its questions with "answer"."""
    seen = {"errors": [], "questions": [], "answer": True}

    def showerror(title, message, **kwargs):
        seen["errors"].append(message)

    def askyesno(title, message, **kwargs):
        seen["questions"].append(message)
        return seen["answer"]

    monkeypatch.setattr(desktop_app.messagebox, "showerror", showerror)
    monkeypatch.setattr(desktop_app.messagebox, "askyesno", askyesno)
    return seen


@pytest.fixture
def opened(monkeypatch):
    """Record the paths that the app opens."""
    paths = []
    monkeypatch.setattr(desktop_app, "open_path", paths.append)
    return paths


class InlineThread:
    """A stand-in for threading.Thread that runs its target at
    once, so that the tests do not depend on timing."""

    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)

    def join(self):
        pass


@pytest.fixture
def inline_work(monkeypatch):
    # (Only the app's threading: not the threading module itself)
    monkeypatch.setattr(
        desktop_app,
        "threading",
        types.SimpleNamespace(Thread=InlineThread, Event=threading.Event),
    )


@pytest.fixture
def window(root, dialogs, opened, inline_work):
    return desktop_app.StatementsWindow(root)


def choose(window, pdf, output_dir, even=True, individual=True):
    """Do steps 1 to 3, as if from the file dialogs and checkboxes."""
    window.pdf_path = pdf
    window.output_dir = output_dir
    window.make_even.set(even)
    window.make_letters.set(individual)
    window.choices_changed()


def count_letters(output_dir):
    letters_dir = output_dir / letters.INDIVIDUAL_LETTERS_DIR
    return len(list(letters_dir.glob("*.pdf")))


def run(window):
    """Press Go, and handle what the work (done at once, by
    InlineThread) reported."""
    window.go()
    window.poll()
    assert not window.running


def leftovers(output_dir):
    """Temporary folders left behind by the work."""
    return list(output_dir.glob(".new-results-*"))


def is_shown(widget):
    return widget.winfo_manager() == "grid"


def link(window, output):
    """The link to an output, in the results."""
    name, link = window.result_rows[output]
    return link


def shown_links(window):
    return {
        output: link(window, output)["text"]
        for output in window.result_rows
        if is_shown(link(window, output))
    }


def test_go_is_enabled_after_the_steps(window, letters_pdf, tmp_path):
    assert window.go_button.instate(["disabled"])
    choose(window, letters_pdf, tmp_path)
    assert not window.go_button.instate(["disabled"])


def test_both_outputs_are_chosen_at_first(window):
    assert window.make_even.get() and window.make_letters.get()


def test_folder_dialog_can_make_a_folder(window, monkeypatch, tmp_path):
    calls = []

    def askdirectory(**kwargs):
        calls.append(kwargs)
        return str(tmp_path)

    monkeypatch.setattr(desktop_app.filedialog, "askdirectory", askdirectory)
    window.choose_folder()

    assert calls[0]["mustexist"] is False
    assert window.output_dir == tmp_path


def test_go_needs_an_output(window, letters_pdf, tmp_path):
    choose(window, letters_pdf, tmp_path, even=False, individual=False)
    assert window.go_button.instate(["disabled"])


def test_go_makes_the_letters(window, dialogs, letters_pdf, tmp_path):
    choose(window, letters_pdf, tmp_path)
    run(window)

    assert dialogs["errors"] == []
    assert count_letters(tmp_path) == LETTER_COUNT
    assert (tmp_path / "master-double-sided.pdf").exists()
    assert f"{LETTER_COUNT} letters" in window.status["text"]
    assert shown_links(window) == {
        letters.DOUBLE_SIDED_PDF: str(tmp_path / "master-double-sided.pdf"),
        letters.INDIVIDUAL_LETTERS: str(tmp_path / letters.INDIVIDUAL_LETTERS_DIR),
    }
    # Only Start Over (or Quit) is left to do
    assert window.go_button.instate(["disabled"])
    assert window.pdf_button.instate(["disabled"])
    assert window.even_check.instate(["disabled"])
    assert not window.start_over_button.instate(["disabled"])


@pytest.mark.parametrize(
    "even, individual, made",
    [
        (True, False, letters.DOUBLE_SIDED_PDF),
        (False, True, letters.INDIVIDUAL_LETTERS),
    ],
)
def test_go_makes_only_the_chosen_output(
    window, dialogs, letters_pdf, tmp_path, even, individual, made
):
    choose(window, letters_pdf, tmp_path, even, individual)
    run(window)

    assert dialogs["errors"] == []
    path = letters.output_path(letters_pdf, tmp_path, made)
    assert letters.existing_outputs(letters_pdf, tmp_path) == [path]
    assert f"{LETTER_COUNT} letters" in window.status["text"]
    assert shown_links(window) == {made: str(path)}


@pytest.mark.parametrize("output", letters.ALL_OUTPUTS)
@pytest.mark.parametrize("event", ["<Button-1>", "<Return>"])
def test_links_open_the_results(window, opened, letters_pdf, tmp_path, output, event):
    choose(window, letters_pdf, tmp_path)
    run(window)
    # Keys go to the widget with the focus
    window.root.deiconify()
    link(window, output).focus_force()
    window.root.update()
    link(window, output).event_generate(event)

    assert opened == [letters.output_path(letters_pdf, tmp_path, output)]


def test_start_over_clears_everything(window, letters_pdf, tmp_path):
    choose(window, letters_pdf, tmp_path, individual=False)
    run(window)
    window.start_over()

    assert window.pdf_path is None and window.output_dir is None
    assert window.make_even.get() and window.make_letters.get()
    assert shown_links(window) == {}
    assert window.status["text"] == ""
    assert window.go_button.instate(["disabled"])
    assert not window.pdf_button.instate(["disabled"])
    assert not window.letters_check.instate(["disabled"])


def test_work_runs_in_a_thread(window, dialogs, letters_pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_app, "threading", threading)
    choose(window, letters_pdf, tmp_path)
    window.go()
    deadline = time.monotonic() + THREAD_TIMEOUT
    while window.running and time.monotonic() < deadline:
        window.root.update()
        time.sleep(0.01)

    assert not window.running
    assert dialogs["errors"] == []
    assert count_letters(tmp_path) == LETTER_COUNT


def test_no_letters_is_an_error(window, dialogs, tmp_path):
    pdf = tmp_path / "not-letters.pdf"
    write_pdf_without_footers(pdf)
    choose(window, pdf, tmp_path)
    run(window)

    assert dialogs["errors"] == [desktop_app.NO_LETTERS_MESSAGE]
    assert shown_links(window) == {}
    # Nothing was written
    assert sorted(tmp_path.iterdir()) == [pdf]
    # The steps can be done again
    assert not window.go_button.instate(["disabled"])


def test_bad_pdf_is_an_error(window, dialogs, tmp_path):
    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"this is not a PDF")
    choose(window, pdf, tmp_path / "out")
    run(window)

    assert len(dialogs["errors"]) == 1
    assert dialogs["errors"][0].startswith("This PDF could not be")
    assert leftovers(tmp_path / "out") == []


def test_progress_is_shown(window):
    # (window.running is False, so poll() schedules no timer)
    window.events.put(("progress", 3, 10))
    window.poll()

    assert window.progress["value"] == 3
    assert window.progress["maximum"] == 10


def make_earlier_results(output_dir, pdf):
    letters.process_master_pdf(pdf, output_dir)
    stale = output_dir / letters.INDIVIDUAL_LETTERS_DIR / "stale.pdf"
    shutil.copyfile(pdf, stale)
    return stale


def test_replace_declined(window, dialogs, letters_pdf, tmp_path):
    stale = make_earlier_results(tmp_path, letters_pdf)
    dialogs["answer"] = False
    choose(window, letters_pdf, tmp_path)
    window.go()

    assert len(dialogs["questions"]) == 1
    assert not window.running
    assert stale.exists()


def test_replace_accepted(window, dialogs, letters_pdf, tmp_path):
    stale = make_earlier_results(tmp_path, letters_pdf)
    choose(window, letters_pdf, tmp_path)
    run(window)

    assert len(dialogs["questions"]) == 1
    assert not stale.exists()
    assert count_letters(tmp_path) == LETTER_COUNT
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("bad", ["no letters", "not a PDF"])
def test_failure_keeps_the_earlier_results(window, dialogs, letters_pdf, tmp_path, bad):
    pdf = tmp_path / "master.pdf"
    if bad == "no letters":
        write_pdf_without_footers(pdf)
    else:
        pdf.write_bytes(b"this is not a PDF")
    make_earlier_results(tmp_path, letters_pdf)
    before = sorted(tmp_path.rglob("*"))
    choose(window, pdf, tmp_path)
    run(window)

    # Asked to replace them, but they were kept, since nothing new was
    # made
    assert len(dialogs["questions"]) == 1
    assert len(dialogs["errors"]) == 1
    assert sorted(tmp_path.rglob("*")) == before


def test_only_the_chosen_outputs_are_replaced(window, dialogs, letters_pdf, tmp_path):
    stale = make_earlier_results(tmp_path, letters_pdf)
    choose(window, letters_pdf, tmp_path, individual=False)
    run(window)

    assert len(dialogs["questions"]) == 1
    assert letters.INDIVIDUAL_LETTERS_DIR not in dialogs["questions"][0]
    # The earlier letters were left alone
    assert stale.exists()


def test_replace_failure_is_an_error(
    window, dialogs, letters_pdf, tmp_path, monkeypatch
):
    def remove_outputs(input_pdf_path, output_dir, outputs):
        raise OSError("the folder is in use")

    monkeypatch.setattr(desktop_app.pdf, "remove_outputs", remove_outputs)
    stale = make_earlier_results(tmp_path, letters_pdf)
    choose(window, letters_pdf, tmp_path)
    run(window)

    assert len(dialogs["errors"]) == 1
    assert dialogs["errors"][0].startswith("Could not replace the earlier results")
    assert "the folder is in use" in dialogs["errors"][0]
    assert stale.exists()
    assert leftovers(tmp_path) == []


def test_input_that_is_an_earlier_result_is_kept(
    window, dialogs, letters_pdf, tmp_path
):
    pdf = make_earlier_results(tmp_path, letters_pdf)
    choose(window, pdf, tmp_path)
    window.go()

    assert dialogs["errors"] == [desktop_app.INPUT_IS_AN_OUTPUT_MESSAGE]
    assert dialogs["questions"] == []
    assert not window.running
    assert pdf.exists()


def test_input_that_is_an_unchosen_result_is_fine(
    window, dialogs, letters_pdf, tmp_path
):
    # Making only the double-sided PDF leaves the earlier letters
    # alone, so one of them can be the input
    pdf = make_earlier_results(tmp_path, letters_pdf)
    choose(window, pdf, tmp_path, individual=False)
    run(window)

    assert dialogs["errors"] == []
    assert pdf.exists()
    assert (tmp_path / f"{pdf.stem}-double-sided.pdf").exists()


def test_earlier_double_sided_pdf_can_be_the_input(
    window, dialogs, letters_pdf, tmp_path
):
    # It makes a double-sided PDF with a name of its own
    make_earlier_results(tmp_path, letters_pdf)
    pdf = tmp_path / "master-double-sided.pdf"
    choose(window, pdf, tmp_path, individual=False)
    run(window)

    assert dialogs["errors"] == []
    assert dialogs["questions"] == []
    assert pdf.exists()
    assert (tmp_path / "master-double-sided-double-sided.pdf").exists()


@pytest.fixture
def endless_work(monkeypatch):
    """Make the work run in a real thread until the window stops it: it
    writes a partial result in its temporary folder, then reports progress
    (for at most THREAD_TIMEOUT). Returns an Event set once it has begun."""
    monkeypatch.setattr(desktop_app, "threading", threading)
    begun = threading.Event()
    real = letters.process_master_pdf

    def endless(input_pdf_path, output_dir, on_progress=None, outputs=()):
        if on_progress is None:
            # Not the window's work: make_earlier_results'.
            return real(input_pdf_path, output_dir)
        (Path(output_dir) / "partial.pdf").write_bytes(b"partial")
        begun.set()
        deadline = time.monotonic() + THREAD_TIMEOUT
        while time.monotonic() < deadline:
            on_progress(1, 2)
            time.sleep(0.01)
        raise AssertionError("The work was never stopped")

    monkeypatch.setattr(letters, "process_master_pdf", endless)
    return begun


@pytest.fixture
def closed(window, monkeypatch):
    """Record the window's closing, rather than destroy its root."""
    calls = []
    monkeypatch.setattr(window.root, "destroy", lambda: calls.append(True))
    return calls


def start_endless(window, begun, pdf, output_dir):
    """Press Go, with earlier results there; wait for the work to begin."""
    stale = make_earlier_results(output_dir, pdf)
    choose(window, pdf, output_dir)
    window.go()
    assert begun.wait(THREAD_TIMEOUT)
    assert len(leftovers(output_dir)) == 1
    return stale


@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_a_signal_stops_the_work_and_cleans_up(
    window, endless_work, closed, letters_pdf, tmp_path, number
):
    """PS-R-016: the work stops at its next page and removes its temporary
    folder; the earlier results are kept whole; then the window closes."""
    stale = start_endless(window, endless_work, letters_pdf, tmp_path)
    window.on_signal(number, None)
    window.watch_signals()

    assert closed == [True]
    assert window.worker is None
    assert leftovers(tmp_path) == []
    assert stale.exists()
    assert count_letters(tmp_path) == LETTER_COUNT + 1
    assert window.signals == [number]


def test_quitting_while_the_work_runs_stops_it_and_cleans_up(
    window, dialogs, endless_work, closed, letters_pdf, tmp_path
):
    """Quit anyway: the same stop, never a temporary folder left behind."""
    stale = start_endless(window, endless_work, letters_pdf, tmp_path)
    window.quit()

    assert dialogs["questions"][-1].endswith("Quit anyway?")
    assert closed == [True]
    assert leftovers(tmp_path) == []
    assert stale.exists()


def test_without_a_signal_the_window_stays_open(window, closed):
    window.watch_signals()
    window.root.update()
    assert closed == []


def test_a_later_signal_is_noted_too(window):
    """Never ignored (PS-R-016): the first one decides how the app ends."""
    window.on_signal(signal.SIGTERM, None)
    window.on_signal(signal.SIGINT, None)
    assert window.signals == [signal.SIGTERM, signal.SIGINT]


def test_the_app_catches_interrupts_and_ends_by_the_signal(root, monkeypatch):
    """run(): the window takes HUP, INT and TERM; once it closes after one,
    the app ends by that signal (PS-R-016)."""
    handlers, ended = [], []
    monkeypatch.setattr(desktop_app.tk, "Tk", lambda: root)
    monkeypatch.setattr(desktop_app.processes, "catch_interrupts", handlers.append)
    monkeypatch.setattr(desktop_app.processes, "end_by", ended.append)
    monkeypatch.setattr(root, "mainloop", lambda: handlers[0](signal.SIGTERM, None))
    desktop_app.run()

    assert handlers[0].__name__ == "on_signal"
    assert ended == [signal.SIGTERM]


def test_the_app_ends_normally_without_a_signal(root, monkeypatch):
    ended = []
    monkeypatch.setattr(desktop_app.tk, "Tk", lambda: root)
    monkeypatch.setattr(desktop_app.processes, "catch_interrupts", lambda h: None)
    monkeypatch.setattr(desktop_app.processes, "end_by", ended.append)
    monkeypatch.setattr(root, "mainloop", lambda: None)
    desktop_app.run()

    assert ended == []
