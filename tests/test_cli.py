"""Smoke tests for the click CLI surface (no viewer needed)."""

import pytest
from click.testing import CliRunner

from slsync.cli import cli


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], 2),  # bare invocation: usage error (standard click group behaviour)
        (["--help"], 0),
        (["probe", "--help"], 0),
        (["status", "--help"], 0),
        (["publish", "--help"], 0),
        (["unpublish", "--help"], 0),
        (["rm", "--help"], 0),
        (["objects", "--help"], 0),
        (["items", "--help"], 0),
        (["get", "--help"], 0),
        (["put", "--help"], 0),
        (["scripts", "--help"], 0),
        (["start", "--help"], 0),
        (["stop", "--help"], 0),
        (["reset", "--help"], 0),
        (["tail", "--help"], 0),
        (["commands", "list", "--help"], 0),
        (["commands", "run", "--help"], 0),
    ],
)
def test_cli_help(args, expected):
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == expected, result.output
    assert "slsync" in result.output


@pytest.mark.parametrize(
    ("candidate", "wanted", "expected"),
    [
        ("foo", "foo", True),
        ("FOO", "foo", True),  # case-insensitive
        ("foo 1", "foo", True),  # sim duplicate rename
        ("foo 42", "foo", True),
        ("foo 1x", "foo", False),
        ("foobar", "foo", False),  # longer prefix, not a rename
        ("foo_1", "foo", False),
        ("bar", "foo", False),
        ("", "foo", False),
        ("foo", "", False),
    ],
)
def test_is_sim_rename(candidate, wanted, expected):
    from slsync.cli import _is_sim_rename

    assert _is_sim_rename(candidate, wanted) is expected


def test_top_level_help_documents_trace():
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "--trace" in result.output
    assert "stderr" in result.output


def test_session_trace_hook_writes_formatted_frames_to_stderr(capsys):
    from slsync.cli import _session
    from slsync.session import Direction

    s = _session({"url": "ws://127.0.0.1:1", "trace": True, "connect_timeout": 1.0})
    assert s.on_frame is not None
    s.on_frame(Direction.IN, '{"a": 1}', None)
    s.on_frame(Direction.OUT, '{"b": 2}', None)
    captured = capsys.readouterr()
    assert captured.out == ""  # trace goes to stderr, never stdout
    assert captured.err == '[In] {"a": 1}\n[Out] {"b": 2}\n'

    s_off = _session({"url": "ws://127.0.0.1:1", "trace": False, "connect_timeout": 1.0})
    assert s_off.on_frame is None
