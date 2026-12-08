"""The deprecated commands' streamed files (ADM-11 PR 8a).

A command that streams a file (``export census``, ``export pledges`` and
``followup export``, until #2780 retires them) writes the file's bytes, and
nothing else, to standard output and its document to standard error; a
usage error never lands in the operator's file. Moved from
test_admin_reports.py when #2780 retired the System logs commands it was
written for.
"""

import io
import json

import pytest

from parishkit.stewardship import admin_cli

from .admin_cli_helpers.reports import PREAMBLE, streaming


def test_a_streamed_file_reaches_the_binary_buffer_exactly():
    """Bytes go under the text layer, never through its encoding."""
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(raw, encoding="ascii")
    body = "Ünïcode,ok\r\n".encode()
    admin_cli.write_stream(stdout, body)
    assert raw.getvalue() == body
    text = io.StringIO()
    admin_cli.write_stream(text, body)
    assert text.getvalue() == body.decode()


def test_a_streaming_command_writes_only_the_file_to_standard_output(monkeypatch):
    """The bytes alone on standard output; the document on standard error."""

    def handler(args, preamble, runtime, context):
        """A file and its description."""
        context["stream"] = b"a,b\r\n1,2\r\n"
        return {"size": 10}

    code, out, err = streaming(monkeypatch, handler)
    assert code == 0 and out == b"a,b\r\n1,2\r\n"
    [document] = [json.loads(line) for line in err]
    assert document["ok"] and document["result"] == {"size": 10}


def test_a_streaming_commands_refusal_writes_nothing_to_standard_output(
    monkeypatch,
):
    """A refusal is a document on standard error and no bytes at all."""

    def handler(args, preamble, runtime, context):
        """Refused before any file was built."""
        raise PermissionError("no")

    code, out, err = streaming(monkeypatch, handler)
    assert code == 1 and out == b""
    [document] = [json.loads(line) for line in err]
    assert document["error"]["code"] == "denied"


@pytest.mark.parametrize(
    "argv,streamed",
    [
        (["export", "census", "--format", "bogus"], True),
        (["export", "census", "--format", "png"], True),
        (["report", "census", "--bogus"], False),
        # Options before the command words: still the streaming command.
        (["--config", "web.yaml", "export", "census", "--bad"], True),
        (["--config", "web.yaml", "report", "census", "--bad"], False),
    ],
)
def test_a_streaming_commands_usage_error_goes_to_standard_error(argv, streamed):
    """A usage error never lands in the operator's file, only on standard error."""
    out, err = io.StringIO(), io.StringIO()
    code = admin_cli.main(
        [*argv, "--config", "web.yaml", "--session-stdin"],
        stdin=io.BytesIO(PREAMBLE),
        stdout=out,
        stderr=err,
    )
    assert code == 2
    written = err.getvalue() if streamed else out.getvalue()
    assert (out.getvalue() if streamed else err.getvalue()) == ""
    assert json.loads(written)["error"]["code"] == "usage"
