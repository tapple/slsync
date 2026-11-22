---
name: slsync-traces
description: Read and analyse slsync wire trace captures (evidence/*.log) — list frames, dump frame payloads, histogram item/prim/object field sets, validate frames against slsync.models. Use when inspecting viewer wire data, checking protocol drift between viewers or vs the spec, or answering shape questions about object.list/object.publish payloads.
---

# slsync wire trace reading

All trace reading goes through `tools/trace.py` — do not write one-off
parsers; extend the tool instead.

Run from the repo root:

    uv run python tools/trace.py frames [FILES...]
    uv run python tools/trace.py show IDX [FILES...]
    uv run python tools/trace.py objects [FILES...]
    uv run python tools/trace.py prims [FILES...]
    uv run python tools/trace.py items [FILES...]
    uv run python tools/trace.py validate [FILES...]

No files given → all evidence/*.log. Non-matching lines are skipped
(repro-compile-*.log are session logs, not wire traces).

## Format

Canonical line (session.format_raw_frame):

    [HH:MM:SS.mmm in ] <raw JSON>      [HH:MM:SS.mmm out] <raw JSON>

(direction left-padded to 3 chars, local time). Evidence naming
convention:

    <what>-wire-<YYYYMMDD>T<HHMM>Z-<port>-<viewer>.log

9020 = Alchemy, 9021 = official SL viewer. The exact viewer version is
in the session.handshake frame of each capture — note it when naming.

## Taking a new capture

    uv run slsync --url ws://127.0.0.1:<port> --trace ls 2> evidence/<what>-wire-$(date -u +%Y%m%dT%H%MZ)-<port>-<viewer>.log

Frames go to STDERR (stdout keeps the command's normal output).
`SLSYNC_URL` may point at a different viewer than you want — always
pass --url explicitly. Announce live probes per AGENTS.md; prefer
read-only calls (ls, status, probe).

## Context

- Spec: external-editor-json-rpc.md (TypeScript interfaces).
- Typed models + observed drift: src/slsync/models.py (module docstring);
  pinned by tests/test_models.py in invariant form, not exact sets —
  the captures span viewer versions whose field sets differ.
- `validate` runs every object/prim/item through the models; a failure
  means the wire sent something the model doesn't cover. Investigate,
  then update the model and the tests in the same change.
