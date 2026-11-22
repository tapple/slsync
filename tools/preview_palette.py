#!/usr/bin/env python3
"""Render the final tail palette (13 kinds, basic ANSI only). Run in a real
terminal:
    python3 tools/preview_palette.py
Human mode: system notifications print just the method; raw/trace mode uses
[in ]/[out] markers (column-aligned) with the whole line colored by kind.
"""

RESET = "\x1b[0m"

YELLOW = "33"      # owner_say
RED = "31"         # debug, error, response_error
GREY = "90"        # system
CYAN = "36"        # call, call_in
GREEN = "32"       # response_ok, response_out_ok
BROKEN = "41;97"   # malformed, invalid, invalid_response: white on red


def line(code, text):
    print(f"\x1b[{code}m{text}{RESET}")


print("== human mode: world events (default --kinds) ==")
line(YELLOW, "[12:00:00] Object: hello from script              (owner_say)")
line(RED, "[12:00:00] Object: llDebug output                    (debug)")
line(RED, "[12:00:00] ERR  Object line 4: expected '}'          (error: LSL + Luau same)")
print()
print("== human mode: system notifications (method only) ==")
for m in ("object.update", "script.compiled", "object.publish",
          "object.unpublish", "session.ok", "viewer.whatever"):
    line(GREY, f"[12:00:00] {m}")
print()
print("== human mode: call traffic ==")
line(CYAN, "[12:00:00] CALL ->  system.ping (id 1)              (call)")
line(CYAN, "[12:00:00] CALL <-  session.handshake (id rpc_1066) (call_in)")
line(GREEN, "[12:00:00] RESP <-  id 1 ok                         (response_ok)")
line(GREEN, "[12:00:00] RESP ->  id rpc_1066 ok                  (response_out_ok)")
line(RED, "[12:00:00] RESP <-  id 7 error (-32602: Item not found in prim inventory)  (response_error)")
line(RED, "[12:00:00] RESP ->  id 5 error (-32601: Method not found)  (response_out_error)")
print()
print("== human mode: protocol errors (white on red) ==")
line(BROKEN, "[12:00:00] BAD  this is {not json                 (malformed)")
line(BROKEN, '[12:00:00] BAD  {"foo": 1}                         (invalid)')
line(BROKEN, "[12:00:00] BAD  response id 3 (no result or error) (invalid_response)")
print()
print("== raw / trace mode: [in ]/[out] markers, whole line colored by kind ==")
line(CYAN, '[in ] {"id":"rpc_1066","jsonrpc":"2.0","method":"session.handshake",...}')
line(GREY, '[in ] {"jsonrpc":"2.0","method":"session.ok"}')
line(GREY, '[in ] {"jsonrpc":"2.0","method":"object.update","params":{"object_id":"bb428..."}}')
line(CYAN, '[out] {"jsonrpc": "2.0", "id": 1, "method": "system.ping", "params": {"timestamp": 1}}')
line(GREEN, '[in ] {"id":1,"jsonrpc":"2.0","result":{"pong":"pong","server_time":123}}')
line(RED, '[in ] {"id":7,"jsonrpc":"2.0","error":{"code":-32602,"message":"Item not found in prim inventory"}}')
line(BROKEN, "[in ] not json at all")
line(GREY, '[out] {"jsonrpc": "2.0", "method": "session.disconnect", "params": {"reason": 0}}')
