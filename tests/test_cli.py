"""Smoke tests for the click CLI surface (no viewer needed)."""

import json
import re

import pytest
import click
from click.testing import CliRunner

from slsync.cli import cli


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], 2),  # bare invocation: usage error (standard click group behaviour)
        (["--help"], 0),
        (["ls", "--help"], 0),
        (["publish", "--help"], 0),
        (["unpublish", "--help"], 0),
        (["get", "--help"], 0),
        (["put", "--help"], 0),
        (["mv", "--help"], 0),
        (["setperms", "--help"], 0),
        (["describe", "--help"], 0),
        (["rm", "--help"], 0),
        (["start", "--help"], 0),
        (["stop", "--help"], 0),
        (["reset", "--help"], 0),
        (["status", "--help"], 0),
        (["probe", "--help"], 0),
        (["tail", "--help"], 0),
        (["commands", "list", "--help"], 0),
        (["commands", "run", "--help"], 0),
    ],
)
def test_cli_help(args, expected):
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == expected, result.output
    assert "slsync" in result.output


def test_resolve_prim_or_item_precedence():
    from slsync.cli import _resolve_prim_or_item_or_die

    o1 = "11111111-1111-1111-1111-111111111111"
    p2 = "22222222-2222-2222-2222-222222222222"
    p3 = "33333333-3333-3333-3333-333333333333"
    i1 = "44444444-4444-4444-4444-444444444444"
    objs = [
        {
            "object_id": o1,
            "object_name": "Obj",
            "inventory": [{"item_id": i1, "name": "Child", "type": "script"}],
            "linked_objects": [
                {"link_id": p2, "link_number": 2, "link_name": "Child", "inventory": []},
                {"link_id": p3, "link_number": 3, "link_name": "Spur", "inventory": []},
            ],
        }
    ]
    # Item beats prim on the same two-segment address (name collision).
    kind, prim, item = _resolve_prim_or_item_or_die(objs, "Obj/Child")
    assert (kind, item["item_id"]) == ("item", i1)
    # No item named Spur: falls through to the child prim.
    kind, prim, item = _resolve_prim_or_item_or_die(objs, "Obj/Spur")
    assert (kind, prim["id"], item) == ("prim", p3, None)
    # Bare object name: root prim (no item named 'Obj').
    kind, prim, item = _resolve_prim_or_item_or_die(objs, "Obj")
    assert (kind, prim["id"], item) == ("prim", o1, None)
    # Canonical ':' form is item-only (uuid prim, searchable in any object).
    kind, prim, item = _resolve_prim_or_item_or_die(objs, f"{o1}:{i1}")
    assert (kind, item["item_id"]) == ("item", i1)
    with pytest.raises(click.ClickException):
        _resolve_prim_or_item_or_die(objs, f"{p2}:{i1}")  # i1 not in prim p2
    # Matches neither.
    with pytest.raises(click.ClickException):
        _resolve_prim_or_item_or_die(objs, "Obj/Nope")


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


def test_put_stdin_dash_passes_argument_validation():
    # F18: '-' used to be rejected by click.Path(exists=True) before any
    # connection was attempted. Now it must get through to the session
    # layer (which fails for want of a live viewer, in a different way).
    result = CliRunner().invoke(
        cli, ["--url", "ws://127.0.0.1:1", "put", "-", "Obj"], input="hello"
    )
    assert "does not exist" not in result.output
    assert result.exit_code != 0  # no viewer at that URL


def test_top_level_help_is_sectioned():
    # F23: commands are grouped logically in --help.
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    for section in ("Inspect:", "Transfer:", "Edit:", "Lifecycle:", "Stream:", "Viewer:"):
        assert section in result.output, section
    order = [result.output.index(s) for s in
             ("Inspect:", "Transfer:", "Edit:", "Lifecycle:", "Stream:", "Viewer:")]
    assert order == sorted(order)
    for cmd in ("ls", "status", "probe", "get", "put", "mv", "rm", "setperms",
                "describe", "publish", "unpublish", "start", "stop", "reset",
                "tail", "commands"):
        assert f"\n  {cmd} " in result.output or f"  {cmd}\n" in result.output, cmd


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
    lines = captured.err.splitlines()
    assert re.fullmatch(r'\[\d{2}:\d{2}:\d{2}\.\d{3} in \] \{"a": 1\}', lines[0])
    assert re.fullmatch(r'\[\d{2}:\d{2}:\d{2}\.\d{3} out\] \{"b": 2\}', lines[1])

    s_off = _session({"url": "ws://127.0.0.1:1", "trace": False, "connect_timeout": 1.0})
    assert s_off.on_frame is None


@pytest.mark.parametrize(
    ("direction", "frame_parsed", "expected_kind"),
    [
        # Inbound notifications: world events by method, everything else system.
        (
            "IN",
            {
                "jsonrpc": "2.0",
                "method": "runtime.debug",
                "params": {"channel": "owner_say", "object_id": "o", "message": "hi"},
            },
            "owner_say",
        ),
        (
            "IN",
            {"jsonrpc": "2.0", "method": "runtime.debug",
             "params": {"object_id": "o", "message": "hi"}},
            "debug",
        ),
        # All runtime.error share one kind (LSL and Luau alike).
        (
            "IN",
            {
                "jsonrpc": "2.0",
                "method": "runtime.error",
                "params": {"object_id": "o", "message": "boom",
                           "stack": ["x", "lua_script:f.lua:1"]},
            },
            "error",
        ),
        ("IN", {"jsonrpc": "2.0", "method": "object.update", "params": {"object_id": "o"}}, "system"),
        ("IN", {"jsonrpc": "2.0", "method": "object.publish", "params": {"object": {}}}, "system"),
        ("IN", {"jsonrpc": "2.0", "method": "session.ok"}, "system"),
        ("IN", {"jsonrpc": "2.0", "method": "viewer.whatever", "params": {}}, "system"),
        # Requests and responses: by shape and direction.
        (
            "IN",
            {"jsonrpc": "2.0", "id": "rpc_9", "method": "session.handshake", "params": {}},
            "call_in",
        ),
        ("IN", {"jsonrpc": "2.0", "id": 1, "result": {"pong": "pong"}}, "response_ok"),
        ("IN", {"jsonrpc": "2.0", "id": 7, "error": {"code": -32602, "message": "nope"}}, "response_error"),
        ("OUT", {"jsonrpc": "2.0", "id": 1, "method": "system.ping", "params": {}}, "call"),
        ("OUT", {"jsonrpc": "2.0", "id": "rpc_9", "result": {}}, "response_out_ok"),
        ("OUT", {"jsonrpc": "2.0", "id": 5, "error": {"code": -32601, "message": "nope"}}, "response_out_error"),
        ("OUT", {"jsonrpc": "2.0", "method": "session.disconnect", "params": {"reason": 0}}, "system"),
        # Protocol errors.
        ("IN", None, "malformed"),
        ("IN", {"foo": 1}, "invalid"),
        ("IN", {"jsonrpc": "2.0", "method": "object.update", "result": {}}, "invalid"),
        ("IN", {"jsonrpc": "2.0", "id": 3}, "invalid_response"),
    ],
)
def test_classify_tail_frame(direction, frame_parsed, expected_kind):
    from slsync.cli import TailKind, _classify_tail_frame
    from slsync.session import Direction

    d = Direction.IN if direction == "IN" else Direction.OUT
    assert _classify_tail_frame(d, frame_parsed) is TailKind(expected_kind)


def test_tail_kinds_derived_from_enum():
    from slsync.cli import TAIL_KINDS, TailKind

    assert TAIL_KINDS == tuple(k.value for k in TailKind)
    assert len(TAIL_KINDS) == len(set(TAIL_KINDS))


def test_tail_colors_total_and_basic_ansi():
    from slsync.cli import TAIL_COLORS, TailKind

    # Every kind has a colour (the classifier is total, so every printed
    # line is colourable)...
    assert set(TAIL_COLORS) == set(TailKind)
    # ...and basic ANSI (16 colours) only: tweakable via the terminal palette.
    basic = {
        "30", "31", "32", "33", "34", "35", "36", "37",
        "40", "41", "42", "43", "44", "45", "46", "47",
        "90", "91", "92", "93", "94", "95", "96", "97", "0",
    }
    for code in TAIL_COLORS.values():
        assert all(part in basic for part in code.split(";")), code


def test_fmt_tail_line_layouts():
    from slsync.cli import TAIL_COLORS, TailKind, _fmt_tail_line

    line = _fmt_tail_line(
        TailKind.CALL, "{}",
        {"jsonrpc": "2.0", "id": 1, "method": "system.ping", "params": {}},
    )
    assert "CALL ->" in line and "system.ping" in line and "id 1" in line

    line = _fmt_tail_line(
        TailKind.CALL_IN, "{}",
        {"jsonrpc": "2.0", "id": "rpc_9", "method": "session.handshake", "params": {}},
    )
    assert "CALL <-" in line and "session.handshake" in line

    line = _fmt_tail_line(TailKind.RESPONSE_OK, "{}", {"jsonrpc": "2.0", "id": 1, "result": {}})
    assert "RESP <-" in line and "ok" in line

    line = _fmt_tail_line(
        TailKind.RESPONSE_OUT_ERROR, "{}",
        {"jsonrpc": "2.0", "id": 5, "error": {"code": -32601, "message": "nope"}},
    )
    assert "RESP ->" in line and "-32601" in line

    # System notifications print just the method.
    line = _fmt_tail_line(
        TailKind.SYSTEM, "{}",
        {"jsonrpc": "2.0", "method": "object.update", "params": {"object_id": "o"}},
    )
    assert line.split()[-1] == "object.update"

    bad = _fmt_tail_line(TailKind.MALFORMED, "this is {not json\nline two", None)
    assert "BAD" in bad and "this is {not json" in bad and "\n" not in bad

    # Colour comes from TAIL_COLORS, not the layout branches.
    line = _fmt_tail_line(
        TailKind.ERROR, "{}",
        {"params": {"object_name": "O", "message": "boom", "line": 1, "error": "boom"}},
        color=True,
    )
    assert f"\x1b[{TAIL_COLORS[TailKind.ERROR]}m" in line
    plain = _fmt_tail_line(
        TailKind.ERROR, "{}",
        {"params": {"object_name": "O", "message": "boom", "line": 1, "error": "boom"}},
    )
    assert "\x1b[" not in plain
