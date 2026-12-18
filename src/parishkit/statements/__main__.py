"""Start the Statements desktop app: ``python -m parishkit.statements``.

The built apps start here too (parishkit.statements.build). Statements has
no console entry point (docs/specs/statements/spec.md, "Departures from
the repository's conventions").

``--self-test MASTER.pdf OUTPUT_DIR`` checks a built app without showing
its window: it loads the window, logo included, then processes the PDF into
OUTPUT_DIR, and exits 0. A built Windows app has no console, so a failure,
an import's included, is written to OUTPUT_DIR/SELF_TEST_ERROR_FILE.
"""

import faulthandler
import sys
import traceback
from pathlib import Path

SELF_TEST_ERROR_FILE = "self-test-error.txt"
# In a self-test, if the app has not finished by then, dump where it is
# stuck and exit.
SELF_TEST_TIMEOUT = 120


def self_test_output(argv):
    """The self-test's output folder, when argv asks for one; else None."""
    if len(argv) == 4 and argv[1] == "--self-test":
        return Path(argv[3])
    return None


def fail_self_test(output):
    """Write the current exception to the self-test's output folder, and
    exit 1."""
    output.mkdir(parents=True, exist_ok=True)
    (output / SELF_TEST_ERROR_FILE).write_text(traceback.format_exc())
    sys.exit(1)


def self_test(input_pdf, output):
    """Load the window without showing it, then process input_pdf into
    output; exit 0, or 1 with the error in output/SELF_TEST_ERROR_FILE."""
    import tkinter as tk

    from parishkit.statements import pdf, window

    output.mkdir(parents=True, exist_ok=True)
    # Kept open until the process exits, for faulthandler.
    hang_file = open(output / SELF_TEST_ERROR_FILE, "w")  # noqa: SIM115
    faulthandler.dump_traceback_later(SELF_TEST_TIMEOUT, exit=True, file=hang_file)
    try:
        root = tk.Tk()
        root.withdraw()
        window.StatementsWindow(root)
        root.update()
        root.destroy()
        results = pdf.process_master_pdf(input_pdf, output)
        if results.letter_count == 0:
            raise RuntimeError(window.NO_LETTERS_MESSAGE)
    except Exception:
        faulthandler.cancel_dump_traceback_later()
        hang_file.close()
        fail_self_test(output)
    faulthandler.cancel_dump_traceback_later()
    hang_file.close()
    (output / SELF_TEST_ERROR_FILE).unlink()
    sys.exit(0)


def main(argv=None):
    """Run the self-test when asked to, else show the window."""
    argv = sys.argv if argv is None else argv
    output = self_test_output(argv)
    if output:
        try:
            self_test(argv[2], output)
        except ImportError:
            # A built app missing a module would otherwise show a dialog
            # and wait for a click.
            fail_self_test(output)
    from parishkit.statements import window

    window.run()


if __name__ == "__main__":
    main()
