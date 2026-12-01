#!/usr/bin/env python3
"""Pull an explored object's inventory into a local directory (bulk `get`).

One persistent editor-WS session, one `object.content.get` per item, files
written with the EXACT item name plus an extension (notecard -> .txt,
script -> .lsl, overridable with --ext). Envelopes are unwrapped by the
viewer. Files are overwritten in place, so re-running is a refresh.

Not a `slsync` subcommand yet — see the promotion entry in TASKS.md.
Addressing note for that work: `/` and `:` are both valid SL asset name
chars; `|` (and newline) are the only ASCII chars that cannot appear in
SL asset names, so `|` is the leading separator candidate.

Usage (from the slsync repo root):
  uv run python tools/pull-inventory.py "<object name>" --type notecard --dest /tmp/pull-deer

Exit status: 0 if every item pulled, 1 if any failed (failed list printed
at the end), 2 if nothing matched.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import sys

import anyio

from slsync import objects as O  # noqa: F401 - _all_prims is private but stable
from slsync.session import ViewerRPCError, ViewerSession

GET_TIMEOUT = 45.0  # keep in sync with cli.py GET_TIMEOUT (viewer compile+save can take ~30 s)
DEFAULT_EXT = {"notecard": ".txt", "script": ".lsl"}


async def pull(
    url: str,
    connect_timeout: float,
    object_ref: str,
    item_type: str | None,
    name_glob: str | None,
    dest: str,
    ext: str | None,
) -> int:
    async with ViewerSession(url, timeout=connect_timeout) as s:
        objs = await O.fetch_published(s, timeout=connect_timeout)
        obj = O.find_object(objs, object_ref)
        items: list[tuple[dict, dict]] = []
        for prim in O._all_prims(obj):
            for item in prim.get("inventory", []):
                if item_type and item.get("type") != item_type:
                    continue
                if name_glob and not fnmatch.fnmatch(item.get("name", ""), name_glob):
                    continue
                items.append((prim, item))
        if not items:
            print(
                f"no items match (object {object_ref!r}, type {item_type!r}, glob {name_glob!r})",
                file=sys.stderr,
            )
            return 2
        print(
            f"pulling {len(items)} item(s) from {obj.get('object_name')!r} to {dest!r}",
            file=sys.stderr,
            flush=True,
        )
        ok: list[str] = []
        failed: list[tuple[str, str]] = []
        for i, (prim, item) in enumerate(items, 1):
            name = item.get("name", "unnamed")
            suffix = ext if ext is not None else DEFAULT_EXT.get(item.get("type", ""), "")
            path = os.path.join(dest, name + suffix)
            try:
                r = await s.call(
                    "object.content.get",
                    {"prim_id": prim["id"], "item_id": item["item_id"]},
                    timeout=GET_TIMEOUT,
                )
                content = r.get("content", "")
                if content and not content.endswith("\n"):
                    content += "\n"
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
                ok.append(name)
                print(f"[{i}/{len(items)}] {name}  ({len(content)} chars)", flush=True)
            except ViewerRPCError as e:
                if "Asset not found" not in e.message:
                    failed.append((name, str(e)))
                    print(f"[{i}/{len(items)}] FAIL {name}: {e}", file=sys.stderr, flush=True)
                    continue
                # Name-only notecard (no asset): the viewer UI opens it empty.
                open(path, "w", encoding="utf-8").close()
                ok.append(name)
                print(f"[{i}/{len(items)}] {name}  (name-only, no asset; empty file)", flush=True)
            except Exception as e:  # noqa: BLE001 - keep going; report at the end
                failed.append((name, str(e)))
                print(f"[{i}/{len(items)}] FAIL {name}: {e}", file=sys.stderr, flush=True)
        print(f"done: {len(ok)} ok, {len(failed)} failed", file=sys.stderr)
        for name, err in failed:
            print(f"  failed: {name}: {err}", file=sys.stderr)
        return 1 if failed else 0


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("object", help="explored object name (exact) or UUID")
    p.add_argument(
        "--type",
        choices=["notecard", "script"],
        default=None,
        help="item type filter (default: all types)",
    )
    p.add_argument(
        "--glob", metavar="PATTERN", help="fnmatch on the item name (e.g. 'IMA:*'); default: all"
    )
    p.add_argument("--dest", required=True, help="directory to write into (created if missing)")
    p.add_argument(
        "--ext",
        help="file extension appended to every name (default: .txt for notecards, .lsl for scripts)",
    )
    p.add_argument("--url", default="ws://127.0.0.1:9020", help="editor WS URL (default: Alchemy :9020)")
    p.add_argument("--connect-timeout", type=float, default=15.0, help="connect+handshake timeout (s)")
    a = p.parse_args()
    os.makedirs(a.dest, exist_ok=True)
    sys.exit(
        anyio.run(
            pull, a.url, a.connect_timeout, a.object, a.type, a.glob, a.dest, a.ext
        )
    )


if __name__ == "__main__":
    main()
