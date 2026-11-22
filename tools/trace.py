#!/usr/bin/env python3
"""Read slsync wire trace captures (canonical --trace / tail --raw format).

Trace line format (session.format_raw_frame):
    [HH:MM:SS.mmm in ] <raw JSON>     /     [HH:MM:SS.mmm out] <raw JSON>
(direction left-padded to 3 chars, local time). Lines that do not match
are skipped — evidence/ also holds session logs that are NOT wire traces
(e.g. the repro-compile-*.log files).

Evidence naming convention (wire captures):
    <what>-wire-<YYYYMMDD>T<HHMM>Z-<port>-<viewer>.log
e.g. linkset-wire-20261122T1721Z-9020-alchemy.log
Viewers: 9020 = Alchemy, 9021 = official SL viewer (AGENTS.md).

Commands (each takes one or more files; default: all evidence/*.log):
    frames      one line per frame: direction, kind, method or id, bytes
    show IDX    pretty-print frame IDX (0-based, per file)
    objects     published objects: key set + key fields + inventory/prim counts
    prims       linked prims: key set + perms presence + inventory count
    items       inventory items: key-set histogram (all inventories)
    validate    validate every object/prim/item against slsync.models
                (Object/Prim/Item); prints failures with the first error

Usage:
    uv run python tools/trace.py frames [FILES...]
    uv run python tools/trace.py objects evidence/some-capture.log
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

FRAME = re.compile(r"^\[\d\d:\d\d:\d\d\.\d\d\d (in |out)\] (.*)$")
REPO_ROOT = Path(__file__).resolve().parent.parent


def default_files() -> list[Path]:
    ev = REPO_ROOT / "evidence"
    return sorted(ev.glob("*.log")) if ev.is_dir() else []


def load_frames(files: list[Path]) -> list[tuple[Path, int, str, dict | None]]:
    """[(file, line_no, direction, parsed-or-None)] for matching lines."""
    out: list[tuple[Path, int, str, dict | None]] = []
    for path in files:
        for i, line in enumerate(path.read_text().splitlines(), 1):
            m = FRAME.match(line.strip())
            if not m:
                continue
            direction = "in" if m.group(1) == "in " else "out"
            try:
                parsed = json.loads(m.group(2))
            except json.JSONDecodeError:
                parsed = None
            out.append((path, i, direction, parsed))
    return out


def walk_shapes(frame: dict | None) -> tuple[list[dict], list[dict], list[dict]]:
    """Return (objects, prims, items) found anywhere in a frame payload."""
    objects: list[dict] = []
    prims: list[dict] = []
    items: list[dict] = []

    def walk(o):
        if isinstance(o, dict):
            if {"object_id", "object_name", "inventory"} <= o.keys():
                objects.append(o)
            elif {"link_id", "link_name", "inventory"} <= o.keys():
                prims.append(o)
            elif {"item_id", "name", "type"} <= o.keys():
                items.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(frame)
    return objects, prims, items


def collect(files: list[Path]) -> tuple[list[dict], list[dict], list[dict]]:
    objs, prims, items = [], [], []
    for _, _, _, frame in load_frames(files):
        if frame is None:
            continue
        o, p, i = walk_shapes(frame)
        objs += o
        prims += p
        items += i
    return objs, prims, items


def cmd_frames(files: list[Path]) -> int:
    for path, line_no, direction, frame in load_frames(files):
        if frame is None:
            print(f"{path.name}:{line_no} {direction}  <unparseable>")
            continue
        kind = frame.get("method") or ("response" if "result" in frame or "error" in frame else "?")
        fid = frame.get("id")
        extra = f" id={fid}" if fid is not None else ""
        print(f"{path.name}:{line_no} {direction:<3} {kind}{extra}  {len(json.dumps(frame))}B")
    return 0


def cmd_show(files: list[Path], idx: int) -> int:
    shown = 0
    for path in files:
        frames = [f for (_, _, _, f) in load_frames([path]) if f is not None]
        if idx < len(frames):
            print(f"=== {path.name} frame {idx} ===")
            print(json.dumps(frames[idx], indent=2))
            shown += 1
    if not shown:
        print(f"no frame {idx} in {files}", file=sys.stderr)
        return 1
    return 0


def _keys(d: dict) -> str:
    return ",".join(sorted(d.keys()))


def cmd_objects(files: list[Path]) -> int:
    objs, _, _ = collect(files)
    if not objs:
        print("no objects found")
        return 1
    for o in objs:
        perms = o.get("permissions") or {}
        print(
            f"OBJECT {o.get('object_name')!r} id={o.get('object_id')} "
            f"region={o.get('region')!r} owner={o.get('owner_id')} "
            f"can_save_back={o.get('can_save_back')!r} "
            f"perms O=0x{perms.get('owner', 0):05X} N={'-' if 'next_owner' not in perms else '0x%05X' % perms['next_owner']} "
            f"items={len(o.get('inventory', []))} prims={len(o.get('linked_objects', []) or [])}"
        )
        print(f"    keys: {_keys(o)}")
    return 0


def cmd_prims(files: list[Path]) -> int:
    _, prims, _ = collect(files)
    if not prims:
        print("no linked prims found")
        return 1
    for p in prims:
        perms = p.get("permissions") or {}
        missing = [k for k in ("owner", "next_owner") if k not in perms]
        print(
            f"PRIM #{p.get('link_number')} {p.get('link_name')!r} id={p.get('link_id')} "
            f"items={len(p.get('inventory', []))} perms_missing={missing or 'none'}"
        )
        print(f"    keys: {_keys(p)}")
    return 0


def cmd_items(files: list[Path]) -> int:
    _, _, items = collect(files)
    if not items:
        print("no items found")
        return 1
    print(f"{len(items)} items total")
    for keys, count in Counter(tuple(sorted(it.keys())) for it in items).most_common():
        print(f"  x{count:<4} {','.join(keys)}")
    return 0


def cmd_validate(files: list[Path]) -> int:
    from pydantic import ValidationError

    from slsync.models import Item, Object, Prim

    objs, prims, items = collect(files)
    bad = 0
    for label, seq, model in (
        ("object", objs, Object),
        ("prim", prims, Prim),
        ("item", items, Item),
    ):
        for d in seq:
            try:
                model.model_validate(d)
            except ValidationError as e:
                bad += 1
                first = e.errors()[0]
                print(
                    f"FAIL {label} {d.get('name') or d.get('object_name') or d.get('item_id')}: "
                    f"{'.'.join(map(str, first['loc']))}: {first['msg']}"
                )
    print(f"{len(objs)} objects, {len(prims)} prims, {len(items)} items — {bad} validation failures")
    return 1 if bad else 0


COMMANDS = {
    "frames": cmd_frames,
    "objects": cmd_objects,
    "prims": cmd_prims,
    "items": cmd_items,
    "validate": cmd_validate,
}


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in (*COMMANDS, "show", "-h", "--help"):
        print(__doc__)
        return 2 if len(argv) >= 2 else 0
    cmd = argv[1]
    if cmd == "show":
        if len(argv) < 3 or not argv[2].isdigit():
            print("usage: trace.py show IDX [FILES...]", file=sys.stderr)
            return 2
        files = [Path(a) for a in argv[3:]] or default_files()
        return cmd_show(files, int(argv[2]))
    files = [Path(a) for a in argv[2:] if not a.startswith("-")] or default_files()
    if not files:
        print("no files (evidence/ not found?)", file=sys.stderr)
        return 1
    return COMMANDS[cmd](files)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
