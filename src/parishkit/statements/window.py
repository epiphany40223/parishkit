"""The Statements desktop app's one window (docs/specs/statements/spec.md).

Four steps: choose the master PDF, choose a folder for the results, choose
what to make (a PDF for double-sided printing, and/or the individual
letters), and Go. The work runs in a background thread, which reports to
the window through a queue that the window polls; when it is done, the
window shows a link to each result.

HUP, INT and TERM, and quitting while the work runs, stop the work at its
next page and wait for it to remove its temporary folder (or to finish
moving the new results in, if it has begun), before the window closes; a
signal then ends the app by that signal (PS-R-016).
"""

import contextlib
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

from PIL import Image, ImageTk

from parishkit.statements import logo, pdf, processes

APP_TITLE = "ParishKit Statements"
# What the app does, under its name.
APP_PURPOSE = "End of year contribution PDF processing"
LOGO_FILE = "parishkit-logo.png"
# Written into the built app by parishkit.statements.build.
VERSION_FILE = "version.txt"
# The emblem's width, cropped to its artwork.
LOGO_WIDTH = 120
PATH_WIDTH = 380
POLL_MS = 100
# Links are underlined, so colour is not their only mark (UI-A-006), and
# this blue on the window's light grey passes 4.5:1 (UI-A-001).
LINK_COLOR = "#0b62c4"
# The version line, quieter than the text above it: 6.6:1 on the window's
# light grey (UI-A-001).
QUIET_COLOR = "#555555"
# How long the desktop's opener may take to hand a result to Finder or a
# file manager (PS-R-012); it returns at once.
OPEN_TIMEOUT = 10

NO_LETTERS_MESSAGE = (
    "No letters were found in this PDF.  Make sure that it is a "
    "ParishSoft contribution-letter PDF: each page needs a "
    '"Page X of Y" footer.'
)
INPUT_IS_AN_OUTPUT_MESSAGE = (
    "The PDF you chose is one of the results of an earlier run in this "
    "folder, so making the letters here would delete it.  Choose a "
    "different folder for the results."
)


def resource_path(name):
    """The path of a data file: bundled into the built app, or, from a
    checkout, at the repository's top (the ParishKit logo is shared there,
    not copied)."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / name
    return Path(__file__).resolve().parents[3] / name


def version_text():
    """The version the window shows: the built app's, or, run from a
    checkout, "Development version"."""
    path = resource_path(VERSION_FILE)
    if getattr(sys, "frozen", False) and path.is_file():
        return path.read_text(encoding="utf-8").strip()
    return "Development version"


def load_logo(master):
    """The ParishKit emblem (logo.EMBLEM), off its white paper
    (logo.transparent) and scaled to LOGO_WIDTH, as a Tk image for master's
    window."""
    with Image.open(resource_path(LOGO_FILE)) as file:
        emblem = file.crop(logo.EMBLEM)
        # At twice the width shown, at most, which is a quarter of the work.
        factor = max(1, emblem.width // (2 * LOGO_WIDTH))
        image = logo.transparent(emblem.reduce(factor))
    height = round(image.height * LOGO_WIDTH / image.width)
    image = image.resize((LOGO_WIDTH, height), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(image, master=master)


def open_path(path):
    """Open a file, or show a folder, as Finder or File Explorer would."""
    if sys.platform == "win32":
        os.startfile(path)
        return
    command = "open" if sys.platform == "darwin" else "xdg-open"
    # A failure to open is not worth an error: the path is on the screen.
    try:
        processes.run([command, path], OPEN_TIMEOUT)
    except (OSError, processes.Refused, processes.TimedOut) as error:
        print(f"Could not open {path}: {error}", file=sys.stderr)


def light_on_macos(root):
    """Keep the window light on macOS in dark mode, as it is on Windows:
    the logo's navy lettering would all but vanish on a dark window."""
    if sys.platform == "darwin":
        with contextlib.suppress(tk.TclError):
            root.tk.call(
                "::tk::unsupported::MacWindowStyle", "appearance", root, "aqua"
            )


def make_sharp_on_windows():
    """Ask Windows not to scale the window up, which blurs it."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


class StatementsWindow:
    """The app's one window: four steps, then the results."""

    def __init__(self, root):
        """Lay out the window in root, ready for step 1."""
        self.root = root
        self.pdf_path = None
        self.output_dir = None
        self.events = queue.Queue()
        self.running = False
        # The background work, while it runs, and the flag that stops it.
        self.worker = None
        self.stopping = threading.Event()
        # HUP, INT and TERM, as they arrive (on_signal).
        self.signals = []

        root.title(APP_TITLE)
        root.resizable(False, False)
        light_on_macos(root)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        if sys.platform == "darwin":
            root.createcommand("tk::mac::Quit", self.quit)

        self.bold = font.nametofont("TkDefaultFont").copy()
        self.bold.configure(weight="bold")
        self.title_font = font.nametofont("TkDefaultFont").copy()
        self.title_font.configure(size=18, weight="bold")
        self.small = font.nametofont("TkDefaultFont").copy()
        self.small.configure(size=self.small.cget("size") - 2)
        self.link_font = font.nametofont("TkDefaultFont").copy()
        self.link_font.configure(underline=True)

        frame = ttk.Frame(root, padding=24)
        frame.grid(sticky="nsew")
        # Room to spare (from the title) goes to the chosen paths.
        frame.columnconfigure(1, weight=1)
        self.build_header(frame)
        self.build_steps(frame)
        self.build_footer(frame)
        self.start_over()

    # -- Layout ------------------------------------------------------------

    def build_header(self, frame):
        """The emblem, the app's name, what it does and the version."""
        self.logo = load_logo(frame)
        ttk.Label(frame, image=self.logo).grid(columnspan=2)
        ttk.Label(frame, text=APP_TITLE, font=self.title_font).grid(
            columnspan=2, pady=(12, 0)
        )
        ttk.Label(frame, text=APP_PURPOSE).grid(columnspan=2, pady=(2, 0))
        ttk.Label(
            frame, text=version_text(), font=self.small, foreground=QUIET_COLOR
        ).grid(columnspan=2, pady=(2, 0))
        ttk.Separator(frame).grid(columnspan=2, sticky="ew", pady=16)

    def build_step(self, frame, title, button_text, command):
        """A step: a title, then a button and the path it chose."""
        ttk.Label(frame, text=title, font=self.bold).grid(
            columnspan=2, sticky="w", pady=(8, 4)
        )
        button = ttk.Button(frame, text=button_text, command=command)
        label = ttk.Label(frame, wraplength=PATH_WIDTH)
        row = frame.grid_size()[1]
        button.grid(row=row, column=0, sticky="w")
        label.grid(row=row, column=1, sticky="w", padx=(12, 0))
        return button, label

    def build_steps(self, frame):
        """Steps 1 to 4."""
        self.pdf_button, self.pdf_label = self.build_step(
            frame, "1.  Choose the ParishSoft PDF", "Choose PDF…", self.choose_pdf
        )
        self.folder_button, self.folder_label = self.build_step(
            frame,
            "2.  Choose the folder for the results",
            "Choose Folder…",
            self.choose_folder,
        )
        self.build_choices(frame)
        ttk.Label(frame, text="4.  Make them", font=self.bold).grid(
            columnspan=2, sticky="w", pady=(8, 4)
        )
        self.go_button = ttk.Button(frame, text="Go", command=self.go)
        self.go_button.grid(columnspan=2, sticky="w")

    def build_choices(self, frame):
        """Step 3: a checkbox for each output."""
        ttk.Label(frame, text="3.  Choose what to make", font=self.bold).grid(
            columnspan=2, sticky="w", pady=(8, 4)
        )
        self.make_even = tk.BooleanVar(value=True)
        self.make_letters = tk.BooleanVar(value=True)
        self.even_check = ttk.Checkbutton(
            frame,
            variable=self.make_even,
            command=self.choices_changed,
            text="Make a new PDF that will be friendly for printing double sided",
        )
        self.letters_check = ttk.Checkbutton(
            frame,
            variable=self.make_letters,
            command=self.choices_changed,
            text="Make individual output letters",
        )
        self.even_check.grid(columnspan=2, sticky="w")
        self.letters_check.grid(columnspan=2, sticky="w")

    def build_footer(self, frame):
        """The progress bar, the status, the results and the buttons."""
        self.progress = ttk.Progressbar(frame, length=PATH_WIDTH + 100)
        self.progress.grid(columnspan=2, sticky="ew", pady=(20, 4))
        self.status = ttk.Label(frame, wraplength=PATH_WIDTH + 100)
        self.status.grid(columnspan=2, sticky="w")
        self.build_results(frame)

        buttons = ttk.Frame(frame)
        buttons.grid(columnspan=2, sticky="e", pady=(16, 0))
        self.start_over_button = ttk.Button(
            buttons, text="Start Over", command=self.start_over
        )
        self.quit_button = ttk.Button(buttons, text="Quit", command=self.quit)
        self.start_over_button.grid(row=0, column=0, padx=(0, 8))
        self.quit_button.grid(row=0, column=1)

    def build_results(self, frame):
        """When the work is done: a link to each output that was made."""
        results = ttk.Frame(frame)
        results.grid(columnspan=2, sticky="w", pady=(8, 0))
        self.result_rows = {
            pdf.DOUBLE_SIDED_PDF: self.build_result(
                results, "Double-sided PDF:", pdf.DOUBLE_SIDED_PDF
            ),
            pdf.INDIVIDUAL_LETTERS: self.build_result(
                results, "Individual letters:", pdf.INDIVIDUAL_LETTERS
            ),
        }

    def build_result(self, results, title, output):
        """A row of the results: a title, and a link that opens the output
        when clicked, or when it has the focus and Return or space is
        pressed."""
        name = ttk.Label(results, text=title)
        link = ttk.Label(
            results,
            wraplength=PATH_WIDTH,
            foreground=LINK_COLOR,
            font=self.link_font,
            cursor="hand2",
            takefocus=True,
        )
        row = results.grid_size()[1]
        name.grid(row=row, column=0, sticky="nw", padx=(0, 8), pady=2)
        link.grid(row=row, column=1, sticky="w", pady=2)
        for event in ("<Button-1>", "<Return>", "<space>"):
            link.bind(event, lambda _event: self.open_output(output))
        return name, link

    # -- States ------------------------------------------------------------

    def chosen_outputs(self):
        """The outputs chosen in step 3."""
        chosen = []
        if self.make_letters.get():
            chosen.append(pdf.INDIVIDUAL_LETTERS)
        if self.make_even.get():
            chosen.append(pdf.DOUBLE_SIDED_PDF)
        return tuple(chosen)

    def set_steps_enabled(self, enabled):
        """Enable or disable the steps; Go also needs a PDF, a folder and
        at least one output."""
        state = "!disabled" if enabled else "disabled"
        for widget in (
            self.pdf_button,
            self.folder_button,
            self.even_check,
            self.letters_check,
        ):
            widget.state([state])
        ready = enabled and self.pdf_path and self.output_dir and self.chosen_outputs()
        self.go_button.state(["!disabled" if ready else "disabled"])

    def show_results(self, outputs):
        """Show a link to each of the outputs; hide the others."""
        for output, (name, link) in self.result_rows.items():
            if output in outputs:
                link.configure(text=str(self.output_path(output)))
                name.grid()
                link.grid()
            else:
                name.grid_remove()
                link.grid_remove()

    def start_over(self):
        """Clear everything, ready for step 1."""
        self.pdf_path = None
        self.output_dir = None
        self.pdf_label.configure(text="No PDF chosen")
        self.folder_label.configure(text="No folder chosen")
        self.make_even.set(True)
        self.make_letters.set(True)
        self.progress.configure(value=0)
        self.status.configure(text="")
        self.show_results(())
        self.start_over_button.state(["!disabled"])
        self.set_steps_enabled(True)

    def show_running(self):
        """While the work runs: every step disabled, and "Working…"."""
        self.running = True
        self.set_steps_enabled(False)
        self.start_over_button.state(["disabled"])
        self.progress.configure(value=0, maximum=1)
        self.status.configure(text="Working…")

    def show_done(self, count, outputs):
        """The work is done: say how many letters, and link the results."""
        self.running = False
        self.progress.configure(value=self.progress["maximum"])
        noun = "letter" if count == 1 else "letters"
        self.status.configure(
            text=f"Done!  The PDF had {count} {noun}.  Click to open the results:"
        )
        self.show_results(outputs)
        self.start_over_button.state(["!disabled"])

    def show_failed(self, message):
        """The work failed: say why, and let the steps be used again."""
        self.running = False
        self.progress.configure(value=0)
        self.status.configure(text="")
        self.start_over_button.state(["!disabled"])
        self.set_steps_enabled(True)
        messagebox.showerror(APP_TITLE, message, parent=self.root)

    # -- Actions -----------------------------------------------------------

    def choose_pdf(self):
        """Step 1: choose the master PDF."""
        path = filedialog.askopenfilename(
            parent=self.root,
            title="Choose the ParishSoft PDF",
            filetypes=[("PDF files", "*.pdf")],
        )
        if path:
            self.pdf_path = Path(path)
            self.pdf_label.configure(text=str(self.pdf_path))
            self.set_steps_enabled(True)

    def choose_folder(self):
        """Step 2: choose (or make) the folder for the results."""
        start = self.pdf_path.parent if self.pdf_path else None
        # Without mustexist, the dialog can make a new folder: on macOS, Tk
        # turns its New Folder button off with mustexist.
        path = filedialog.askdirectory(
            parent=self.root,
            title="Choose the folder for the results",
            initialdir=start,
            mustexist=False,
        )
        if path:
            self.output_dir = Path(path)
            self.folder_label.configure(text=str(self.output_dir))
            self.set_steps_enabled(True)

    def choices_changed(self):
        """Step 3 changed: Go may now be ready, or not."""
        self.set_steps_enabled(True)

    def confirm_replace(self, outputs):
        """If earlier results are in the way, ask to replace them; they are
        replaced only once the new results are made."""
        existing = pdf.existing_outputs(self.pdf_path, self.output_dir, outputs)
        if not existing:
            return True
        names = "\n".join(f"    {path.name}" for path in existing)
        return messagebox.askyesno(
            APP_TITLE,
            f"This folder already has results from an earlier run:\n\n"
            f"{names}\n\nReplace them?",
            icon="warning",
            parent=self.root,
        )

    def go(self):
        """Step 4: make the chosen outputs, in a background thread."""
        outputs = self.chosen_outputs()
        if pdf.is_an_output(self.pdf_path, self.output_dir, outputs):
            messagebox.showerror(
                APP_TITLE, INPUT_IS_AN_OUTPUT_MESSAGE, parent=self.root
            )
            return
        if not self.confirm_replace(outputs):
            return
        self.show_running()
        self.stopping.clear()
        self.worker = threading.Thread(target=self.work, args=(outputs,), daemon=True)
        self.worker.start()
        self.root.after(POLL_MS, self.poll)

    def work(self, outputs):
        """Make the outputs (in the background thread), and report each
        step to the window through the queue."""

        def on_progress(done, total):
            """Report the progress, or stop if the window asked."""
            if self.stopping.is_set():
                raise Stopped
            self.events.put(("progress", done, total))

        try:
            results = pdf.process_and_replace(
                self.pdf_path, self.output_dir, on_progress, outputs
            )
            self.events.put(("done", results.letter_count, outputs))
        except Stopped:
            pass
        except pdf.ReplaceError as error:
            self.events.put(("error", str(error)))
        except Exception as error:
            self.events.put(("error", f"This PDF could not be processed:\n\n{error}"))

    def poll(self):
        """Show the background thread's progress, until it is done."""
        while not self.events.empty():
            event = self.events.get()
            if event[0] == "progress":
                self.progress.configure(value=event[1], maximum=event[2])
            elif event[0] == "done" and event[1] == 0:
                self.show_failed(NO_LETTERS_MESSAGE)
            elif event[0] == "done":
                self.show_done(event[1], event[2])
            else:
                self.show_failed(event[1])
        if self.running:
            self.root.after(POLL_MS, self.poll)

    def output_path(self, output):
        """Where one output is written for the chosen PDF and folder."""
        return pdf.output_path(self.pdf_path, self.output_dir, output)

    def open_output(self, output):
        """Open one output, as its link does."""
        open_path(self.output_path(output))

    def quit(self):
        """Close the window, after asking if the work is still running."""
        if self.running and not messagebox.askyesno(
            APP_TITLE,
            "The letters are still being made.  Quit anyway?",
            parent=self.root,
        ):
            return
        self.close()

    def close(self):
        """Stop the work, if it runs, then close the window."""
        self.stop_work()
        self.root.destroy()

    def stop_work(self):
        """Stop the background work at its next page, and wait while it
        removes its temporary folder, or finishes moving the new results
        in if it has begun: the earlier results are never half replaced."""
        if self.worker is not None:
            self.stopping.set()
            self.worker.join()
            self.worker = None

    def on_signal(self, number, _frame):
        """Note HUP, INT or TERM, for watch_signals: a signal handler, which
        must not close the window itself in the middle of a Tk call. Later
        ones are noted too, never ignored (PS-R-016)."""
        self.signals.append(number)

    def watch_signals(self):
        """Close the window once a signal has arrived (on_signal)."""
        if self.signals:
            self.close()
        else:
            self.root.after(POLL_MS, self.watch_signals)


class Stopped(Exception):
    """The window asked the background work to stop."""


def run():
    """Show the window until it is closed, or a signal ends the app by
    that signal once the work has stopped and cleaned up (PS-R-016)."""
    make_sharp_on_windows()
    root = tk.Tk()
    window = StatementsWindow(root)
    processes.catch_interrupts(window.on_signal)
    window.watch_signals()
    root.mainloop()
    if window.signals:
        processes.end_by(window.signals[0])
