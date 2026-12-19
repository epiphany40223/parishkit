"""Bounded Docker Compose commands for the operational and runtime tests."""

import json
import shlex
import subprocess
import time


class ComposeTimeout(subprocess.TimeoutExpired):
    """A Docker command stopped at its limit, saying what, limit and elapsed.

    PS-R-014: the record names the command, its limit and the time it had
    run. The test's failure report in the CI log is the record; the end of
    the command's own output comes with it, since that is what shows where a
    one-off container was stuck.
    """

    def __init__(self, error, elapsed):
        """Wrap ``subprocess.run``'s TimeoutExpired with the measured time."""
        super().__init__(error.cmd, error.timeout, error.output, error.stderr)
        self.elapsed = elapsed

    def __str__(self):
        """The command, its limit and the elapsed time, then its last output."""
        output = ""
        for name, value in (("stdout", self.output), ("stderr", self.stderr)):
            if isinstance(value, bytes):
                value = value.decode(errors="replace")
            if value:
                output += f"\n--- last {name} ---\n{value[-2000:]}"
        return (
            f"Timed out: {shlex.join(self.cmd)} was stopped at its "
            f"{self.timeout:g} s limit after {self.elapsed:.1f} s elapsed" + output
        )


def show_step(line):
    """Show one step's time; the operational scenarios print it past capture."""
    print(line, flush=True)


def step_name(arguments):
    """A Compose command's first words, such as ``run migration``.

    Options, ``NAME=value`` words (one carries a password) and everything
    from an inline script or a configuration path on are left out.
    """
    words = []
    for argument in arguments:
        if argument in ("-c", "-Atc", "--config"):
            break
        if not argument.startswith("-") and "=" not in argument:
            words.append(argument)
    return " ".join(words[:4])


def timed_run(command, timeout, step=None):
    """Run one bounded Docker command; a timeout raises ComposeTimeout.

    A named ``step`` also shows one line with its time and limit, whatever
    its outcome, so that a limit can be sized from passing runs (#3185).
    """
    started = time.monotonic()
    result = expired = None
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired as error:
        expired = error
    elapsed = time.monotonic() - started
    if step:
        outcome = "timed out" if expired else f"exit {result.returncode}"
        show_step(f"COMPOSE_STEP {step}: {elapsed:.1f} s of {timeout:g} s, {outcome}")
    if expired:
        raise ComposeTimeout(expired, elapsed) from expired
    return result


def compose_run(file, project, *arguments, check=True, timeout=60):
    """Every command is scoped to this fixture's UUID Compose project."""
    result = timed_run(
        [
            "docker",
            "compose",
            "--project-name",
            project,
            "--file",
            str(file),
            *arguments,
        ],
        timeout,
        step=step_name(arguments),
    )
    if check and result.returncode:
        detail, problem = "", None
        if arguments[:2] == ("run", "--rm"):
            # The diagnostic re-run is best effort: its own timeout or error
            # becomes a note, never the failure, so the run's non-zero exit
            # and its output stay what the test reports.
            try:
                detail = diagnose(file, project, arguments)
            except Exception as error:
                problem = error
        failure = AssertionError(result.stdout + result.stderr + detail)
        if problem:
            failure.add_note(f"Diagnostic re-run failed: {problem}")
        raise failure
    return result


def diagnose(file, project, arguments):
    """Re-run a failed one-off command to print the CLI's original exception."""
    # This fixture contains synthetic values only. Capture the original
    # exception at the private CLI boundary without weakening production
    # diagnostics or copying any real operator credentials into a report.
    command = arguments[3:] or tuple(
        json.loads(file.read_text())["services"][arguments[2]]["command"]
    )
    script = (
        "import sys, traceback\n"
        "from parishkit.stewardship.cli import main\n"
        "def trace(frame, event, arg):\n"
        "    if (event == 'exception' and\n"
        "            frame.f_code.co_name == 'execute_operator'):\n"
        "        traceback.print_exception(*arg)\n"
        "    return trace\n"
        "sys.settrace(trace)\n"
        "main(sys.argv[1:])\n"
    )
    diagnosis = compose_run(
        file,
        project,
        "run",
        "--rm",
        "--entrypoint",
        "python",
        arguments[2],
        "-c",
        script,
        *command,
        check=False,
    )
    return diagnosis.stdout + diagnosis.stderr
