"""slsync command-line interface (click)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from enum import Enum
from typing import Any, Callable

import anyio
import click

from . import objects as O
from .session import (
    CLIENT_VERSION,
    DEFAULT_URL,
    Direction,
    ViewerError,
    ViewerRPCError,
    ViewerSession,
    format_raw_frame,
)

Obj = dict[str, Any]

# Protocol timeouts: viewer allows 30 s to fetch an asset and up to 60 s for a
# script upload+compile; our client timeouts must exceed those.
GET_TIMEOUT = 45.0
SAVE_TIMEOUT = 75.0


def _execute(obj: Obj, run: Callable[[], Any]) -> Any:
    """Run an async zero-arg function under anyio with uniform error handling."""
    try:
        return anyio.run(run)
    except ViewerError as e:
        click.echo(f"error: {e}", err=True)
        raise SystemExit(1)


def _session(obj: Obj) -> ViewerSession:
    s = ViewerSession(obj["url"], timeout=obj["connect_timeout"])
    if obj["trace"]:
        s.on_frame = _raw_frame_printer(to_stderr=True)
    return s


def _emit_json(payload: Any) -> None:
    click.echo(json.dumps(payload, indent=2))


def _resolve_item_or_die(objs: list[dict], address: str):
    try:
        return O.resolve_item(objs, address)
    except O.AddressError as e:
        raise click.ClickException(str(e)) from e


def _resolve_prim_or_die(objs: list[dict], address: str):
    """Resolve a prim address (uuid/name, or object[/child] path)."""
    try:
        parts = [p for p in address.strip().split("/") if p]
        if not parts:
            raise O.AddressError("empty address")
        obj = O.find_object(objs, parts[0])
        prim_ref = "/".join(parts[1:]) or None
        if prim_ref and len(parts[1:]) == 1 and O.is_uuid(prim_ref):
            found = O.find_prim(obj, prim_ref)
            return obj, found
        return obj, O.find_prim(obj, prim_ref)
    except O.AddressError as e:
        raise click.ClickException(str(e)) from e


def _resolve_prim_or_item_or_die(objs: list[dict], address: str) -> tuple[str, dict, dict | None]:
    """Resolve an address to ("item", prim, item) or ("prim", prim, None).

    Items are tried first: an address that could match both an item and a
    prim (e.g. a child prim and a root-inventory item with the same name)
    resolves to the item. The ':' canonical form is item-only and never
    falls through to prim resolution.
    """
    if ":" in address:
        try:
            _, prim, item = O.resolve_item(objs, address)
            return "item", prim, item
        except O.AddressError as e:
            raise click.ClickException(f"no item matches {address!r}: {e}") from e
    try:
        _, prim, item = O.resolve_item(objs, address)
        return "item", prim, item
    except O.AddressError as item_err:
        try:
            _, prim = _resolve_prim_or_die(objs, address)
            return "prim", prim, None
        except click.ClickException:
            raise click.ClickException(
                f"{address!r} matches no item or prim ({item_err})"
            ) from item_err


# --------------------------------------------------------------------- group


class SectionedHelpGroup(click.Group):
    """click group that lists --help commands in labelled logical sections
    (F23: 'Group commands logically in --help') instead of one alphabetical
    block. Commands missing from every section still appear, under 'Other'.
    """

    SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("Inspect", ("ls", "status", "probe")),
        ("Transfer", ("get", "put")),
        ("Edit", ("mv", "rm", "setperms", "describe")),
        ("Lifecycle", ("publish", "unpublish", "start", "stop", "reset")),
        ("Stream", ("tail",)),
        ("Viewer", ("commands",)),
    )

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        for title, names in self.SECTIONS:
            rows: list[tuple[str, tuple[str, str]]] = []
            for name in names:
                cmd = self.get_command(ctx, name)
                if cmd is None or cmd.hidden:
                    continue
                rows.append((name, cmd))
            if rows:
                limit = max(formatter.width - 6 - max(len(n) for n, _ in rows), 10)
                with formatter.section(title):
                    formatter.write_dl([(n, c.get_short_help_str(limit)) for n, c in rows])
        # Defensive: commands not listed in any section above must stay visible.
        known = {n for _, names in self.SECTIONS for n in names}
        extra = [
            (name, cmd)
            for name in self.list_commands(ctx)
            if name not in known and (cmd := self.get_command(ctx, name)) is not None and not cmd.hidden
        ]
        if extra:
            limit = max(formatter.width - 6 - max(len(n) for n, _ in extra), 10)
            with formatter.section("Other"):
                formatter.write_dl([(n, c.get_short_help_str(limit)) for n, c in extra])


@click.group(
    name="slsync", cls=SectionedHelpGroup, context_settings={"help_option_names": ["-h", "--help"]}
)
@click.option(
    "--url",
    default=DEFAULT_URL,
    show_default=True,
    envvar="SLSYNC_URL",
    help="WebSocket URL of the viewer's editor server.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit raw JSON instead of formatted text.",
)
@click.option(
    "--trace",
    is_flag=True,
    help="Dump every raw WebSocket frame to stderr ([HH:MM:SS.mmm in ]/[out] markers, same as tail --raw).",
)
@click.option(
    "--timeout",
    default=60.0,
    show_default=True,
    type=float,
    help="Per-call timeout in seconds.",
)
@click.option(
    "--connect-timeout",
    default=15.0,
    show_default=True,
    type=float,
    help="Timeout for connect + handshake in seconds.",
)
@click.version_option(CLIENT_VERSION, prog_name="slsync")
@click.pass_context
def cli(ctx: click.Context, url: str, as_json: bool, trace: bool, timeout: float, connect_timeout: float) -> None:
    """Talk to the Second Life viewer's editor WebSocket server."""
    ctx.obj = {
        "url": url,
        "json": as_json,
        "trace": trace,
        "timeout": timeout,
        "connect_timeout": connect_timeout,
    }


# ------------------------------------------------------------------ session


@cli.command()
@click.pass_obj
def status(obj: Obj) -> None:
    """Show viewer identity, session health, and server stats."""

    async def run() -> dict[str, Any]:
        async with _session(obj) as s:
            info = s.handshake
            assert info is not None

            payload: dict[str, Any] = {
                "viewer": {
                    "name": info.viewer_name,
                    "version": info.viewer_version,
                    "agent_id": info.agent_id,
                    "agent_name": info.agent_name,
                    "protocol_version": info.protocol_version,
                    "server_version": info.server_version,
                    "languages": info.languages,
                    "features": info.features,
                }
            }

            t0 = time.monotonic()
            ping = await s.call(
                "system.ping", {"timestamp": int(time.time() * 1000)}, timeout=obj["timeout"]
            )
            payload["ping"] = {**(ping or {}), "rtt_ms": round((time.monotonic() - t0) * 1000, 1)}

            payload["version"] = await s.call("system.getVersion", timeout=obj["timeout"])
            payload["status"] = await s.call("system.status", timeout=obj["timeout"])
            try:
                payload["stats"] = await s.call("system.getStats", timeout=obj["timeout"])
            except ViewerError:
                pass  # undocumented method; not all viewers have it

            return payload

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return

    v = p["viewer"]
    ping = p["ping"]
    lines = [
        f"viewer:   {v['name']} v{v['version']}",
        f"agent:    {v['agent_name'] or '(unknown)'} ({v['agent_id']})",
        f"protocol: {v['protocol_version']} (server api {v['server_version']})",
        f"ping:     {ping.get('pong', '?')} in {ping.get('rtt_ms')} ms",
        f"status:   {(p.get('status') or {}).get('status', '?')}",
    ]
    if v["features"]:
        feats = ", ".join(f"{k}={'on' if val else 'off'}" for k, val in sorted(v["features"].items()))
        lines.append(f"features: {feats}")
    stats = p.get("stats")
    if stats:
        lines.append(
            "stats:    "
            + ", ".join(f"{k}={val}" for k, val in sorted(stats.items()) if k != "uptime")
            + f", uptime={stats.get('uptime')}"
        )
    click.echo("\n".join(lines))


@cli.command()
@click.pass_obj
def probe(obj: Obj) -> None:
    """Connect and exercise the basic read-only methods (sanity check)."""

    async def run() -> dict[str, Any]:
        results: dict[str, Any] = {}
        errors: dict[str, str] = {}
        async with _session(obj) as s:
            for method in (
                "system.getVersion",
                "system.status",
                "system.listMethods",
                "object.list",
                "command.list",
            ):
                try:
                    results[method] = await s.call(method, timeout=obj["timeout"])
                except ViewerError as e:
                    errors[method] = str(e)
        return {"results": results, "errors": errors}

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return

    for method, result in p["results"].items():
        click.echo(f"== {method} ==")
        click.echo(json.dumps(result, indent=2))
        click.echo()
    for method, err in p["errors"].items():
        click.echo(f"== {method} ==\nerror: {err}\n", err=True)


# ------------------------------------------------------------------- objects


@cli.command("ls")
@click.argument("ref", required=False)
@click.option(
    "--scripts",
    is_flag=True,
    help="Show only script items (inventory filter; replaces the old 'scripts list').",
)
@click.pass_obj
def ls(obj: Obj, ref: str | None, scripts: bool) -> None:
    """List explored objects and their inventories (unix-style table).

    REF (optional, exact UUID or name) narrows the view: an object shows
    that object only (was 'objects show'); an object[/child] path shows
    one prim's inventory (was 'items list'). Columns: name, type, vm,
    running state (scripts), and owner/next-owner permission masks
    (move/modify/copy/transfer — the editor server transmits no other
    permission categories). --scripts restricts items to scripts. Item
    ids are in the --json output; names are the addressing form.
    """

    async def run() -> list[dict]:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            if ref is None:
                return objs
            try:
                return [O.find_object(objs, ref)]
            except O.AddressError:
                pass
            try:
                parent, prim = _resolve_prim_or_die(objs, ref)
                return [O.trim_to_prim(parent, prim)]
            except click.ClickException as e:
                raise click.ClickException(
                    f"{ref!r} matches no explored object or prim ({e.message})"
                ) from e

    objs = _execute(obj, run)
    if obj["json"]:
        _emit_json(O.scripts_only_view(objs) if scripts else objs)
        return
    if not objs:
        click.echo(
            "no objects explored. Use 'slsync publish <object_uuid>' "
            "or 'Explore in IDE' in the viewer."
        )
        return
    click.echo(O.ls_table(objs, scripts_only=scripts))


@cli.command("publish")
@click.argument("object_ref")
@click.option(
    "--wait",
    default=15.0,
    show_default=True,
    type=float,
    help="Seconds to wait for the object to be published.",
)
@click.pass_obj
def publish(obj: Obj, object_ref: str, wait: float) -> None:
    """Ask the viewer to start exploring an object (by UUID).

    Requires modify permission on the object. Waits for the object to be
    published and prints its tree.
    """

    async def run() -> dict:
        async with _session(obj) as s:
            r = await s.call(
                "object.request", {"object_id": object_ref}, timeout=obj["timeout"]
            )
            published = None
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                for _, m, p in s.notifications:
                    if m == "object.publish" and p and p.get("object", {}).get("object_id") == object_ref:
                        published = p["object"]
                if published is None:
                    for o in await O.fetch_published(s, timeout=obj["timeout"]):
                        if o["object_id"] == object_ref:
                            published = o
                            break
                if published is not None:
                    break
                await anyio.sleep(0.5)
            return {"request": r, "object": published}

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    if p["object"] is None:
        raise click.ClickException(f"object was accepted but not published within {wait:.0f}s")
    click.echo(O.render_object(p["object"]))


@cli.command("unpublish")
@click.argument("object_ref")
@click.pass_obj
def unpublish(obj: Obj, object_ref: str) -> None:
    """Stop exploring an object (by UUID or name). Idempotent."""

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            try:
                target = O.find_object(objs, object_ref)
            except O.AddressError:
                target = None  # may already be unpublished; let the viewer decide
            if target is None:
                return {"success": False, "object_id": object_ref}
            return await s.call(
                "object.unpublish", {"object_id": target["object_id"]}, timeout=obj["timeout"]
            )

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    if p.get("success"):
        click.echo(f"unpublished {p.get('object_id', object_ref)}")
    else:
        click.echo(f"{object_ref} is not (or no longer) explored")


@cli.command("mv")
@click.argument("src")
@click.argument("dst")
@click.pass_obj
def mv(obj: Obj, src: str, dst: str) -> None:
    """Rename a prim or inventory item in place (SRC = prim or item address).

    DST must be a plain new name (no path, no extension for items): the
    protocol supports in-place renames only (object.modify /
    object.item.modify), not moving an item to another prim. If SRC could
    match both an item and a prim, the item wins. Dispatched, not applied:
    confirmation arrives via object.update.
    """
    if "/" in dst or ":" in dst:
        raise click.ClickException(
            "DST must be a plain new name: the protocol supports in-place "
            "renames only, not moving to another prim"
        )

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            kind, prim, item = _resolve_prim_or_item_or_die(objs, src)
            if kind == "item":
                return await s.call(
                    "object.item.modify",
                    {"prim_id": prim["id"], "item_id": item["item_id"], "name": dst},
                    timeout=obj["timeout"],
                )
            return await s.call(
                "object.modify",
                {"prim_id": prim["id"], "name": dst},
                timeout=obj["timeout"],
            )

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    click.echo(f"dispatched (confirmation arrives via object.update): {p}")


@cli.command("describe")
@click.argument("ref")
@click.argument("description")
@click.pass_obj
def describe(obj: Obj, ref: str, description: str) -> None:
    """Set a prim's or item's description (REF = prim or item address).

    If REF could match both an item and a prim, the item wins. Dispatched,
    not applied: confirmation arrives via object.update.
    """

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            kind, prim, item = _resolve_prim_or_item_or_die(objs, ref)
            if kind == "item":
                return await s.call(
                    "object.item.modify",
                    {"prim_id": prim["id"], "item_id": item["item_id"],
                     "description": description},
                    timeout=obj["timeout"],
                )
            return await s.call(
                "object.modify",
                {"prim_id": prim["id"], "description": description},
                timeout=obj["timeout"],
            )

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    click.echo(f"dispatched (confirmation arrives via object.update): {p}")


@cli.command("setperms")
@click.argument("ref")
@click.argument("next_owner", type=int)
@click.pass_obj
def setperms(obj: Obj, ref: str, next_owner: int) -> None:
    """Set a prim's or item's next-owner permission mask (integer).

    REF = prim or item address; if REF could match both, the item wins.
    Dispatched, not applied: confirmation arrives via object.update.
    """

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            kind, prim, item = _resolve_prim_or_item_or_die(objs, ref)
            if kind == "item":
                return await s.call(
                    "object.item.modify",
                    {"prim_id": prim["id"], "item_id": item["item_id"],
                     "permissions": {"next_owner": next_owner}},
                    timeout=obj["timeout"],
                )
            return await s.call(
                "object.modify",
                {"prim_id": prim["id"], "permissions": {"next_owner": next_owner}},
                timeout=obj["timeout"],
            )

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    click.echo(f"dispatched (confirmation arrives via object.update): {p}")


# --------------------------------------------------------------------- items


@cli.command("rm")
@click.argument("item_ref")
@click.option("-y", "--yes", is_flag=True, help="Do not ask for confirmation.")
@click.pass_obj
def rm(obj: Obj, item_ref: str, yes: bool) -> None:
    """Delete a script or notecard (requires modify permission)."""

    async def run() -> dict:
        if not yes:
            click.confirm(f"delete item {item_ref!r}?", abort=True)
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            _, prim, item = _resolve_item_or_die(objs, item_ref)
            return await s.call(
                "object.item.delete",
                {"prim_id": prim["id"], "item_id": item["item_id"]},
                timeout=obj["timeout"],
            )

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    click.echo(f"deleted {p.get('item_id')}")




# ------------------------------------------------------------- get / put


def _safe_filename(name: str) -> str:
    """Make an inventory name safe to use as a local file name."""
    return re.sub(r'[\\/:*?"<>|]', "_", name)


@cli.command("get")
@click.argument("item_ref")
@click.argument("file", required=False, type=click.Path())
@click.pass_obj
def get(obj: Obj, item_ref: str, file: str | None) -> None:
    """Fetch a script or notecard's content (scp-style).

    ITEM_REF is an item address; FILE may be omitted or '-' for stdout, or a
    directory in which to write the file. Notecard envelopes are unwrapped
    by the viewer. Scripts require copy+modify permission on the item.
    Name-only notecards (an inventory entry with no asset attached) have no
    content: the viewer UI opens them empty while the WS errors — slsync
    treats that error as empty content (NOTES.md, Viewer bug report notes, B13).
    """

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            _, prim, item = _resolve_item_or_die(objs, item_ref)
            try:
                r = await s.call(
                    "object.content.get",
                    {"prim_id": prim["id"], "item_id": item["item_id"]},
                    timeout=GET_TIMEOUT,
                )
                content, name_only = r.get("content", ""), False
            except ViewerRPCError as e:
                if "Asset not found" not in e.message:
                    raise
                # Name-only notecard (no asset attached): the viewer UI opens
                # it as an empty document; the WS errors instead (B13).
                content, name_only = "", True
            p = {
                "object": None,
                "prim_id": prim["id"],
                "item_id": item["item_id"],
                "name": item.get("name"),
                "type": item.get("type"),
                "display_name": O.display_name(item),
                "content": content,
            }
            if name_only:
                p["name_only"] = True
            return p

    p = _execute(obj, run)
    if p.get("name_only"):
        click.echo(f"note: {p['name']!r} is name-only (no asset); empty content", err=True)
    if obj["json"]:
        _emit_json(p)
        return

    content: str = p["content"]
    if file in (None, "-"):
        sys.stdout.write(content)
        if content and not content.endswith("\n"):
            sys.stdout.write("\n")
        return

    path = file
    if os.path.isdir(path):
        path = os.path.join(path, _safe_filename(p["display_name"]))
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    click.echo(f"wrote {len(content)} chars to {path}", err=True)


@cli.command("put")
@click.argument("file")
@click.argument("prim_ref")
@click.argument("name", required=False)
@click.option(
    "--type",
    "item_type",
    default=None,
    type=click.Choice(["script", "notecard"]),
    help="Item type when creating (default: infer from the file extension; "
    "a stdin '-' source with --type script/ notecard makes that type).",
)
@click.option(
    "--vm",
    default=None,
    type=click.Choice(["lsl2", "mono", "luau"]),
    help="Compile target when saving a script (default: keep current).",
)
@click.option("--run", "running", flag_value=True, default=None, help="Run the script after save.")
@click.option("--no-run", "running", flag_value=False, help="Stop the script after save.")
@click.option(
    "--save-timeout",
    default=SAVE_TIMEOUT,
    show_default=True,
    type=float,
    help="Timeout in seconds for item creation and content save (viewer needs up to ~60 s).",
)
@click.pass_obj
def put(obj: Obj, file: str, prim_ref: str, name: str | None, item_type: str | None,
        vm: str | None, running: bool | None, save_timeout: float) -> None:
    """Upload a file to an object (scp-style), creating the item if needed.

    If NAME names an existing item in the prim, its content is replaced.
    Otherwise a new item is created: '.lsl' files become LSL scripts,
    '.luau' and '.lua' files Luau scripts, anything else a notecard; --type
    overrides the inference. '-' reads the content from stdin (empty stdin
    creates an empty item, e.g. an empty notecard). Inventory names carry no
    extension; the simulator may rename a created item if a duplicate name
    exists, and the output shows the actual result.
    """
    if file != "-" and not os.path.isfile(file):
        raise click.ClickException(f"no such file: {file}")

    src_ext: str | None = None
    if file != "-" and os.path.basename(file).lower().endswith((".lsl", ".luau", ".lua")):
        src_ext = os.path.basename(file).rsplit(".", 1)[-1].lower()

    if file == "-":
        content = sys.stdin.read()
        base = name or "pasted"
    else:
        with open(file, "r", encoding="utf-8") as f:
            content = f.read()
        base = name or os.path.basename(file)

    def infer_kind(n: str) -> tuple[str, str | None]:
        low = n.lower()
        if low.endswith(".lsl"):
            return "script", "lsl2"
        if low.endswith((".luau", ".lua")):
            return "script", "luau"
        return "notecard", None

    # Type precedence: explicit --type, then the source file's extension
    # (strongest signal of content type), then the (target) name's extension.
    if item_type:
        item_type, default_vm = ("script", "lsl2") if item_type == "script" else ("notecard", None)
    elif src_ext is not None:
        item_type, default_vm = "script", {"lsl": "lsl2", "luau": "luau", "lua": "luau"}[src_ext]
    else:
        item_type, default_vm = infer_kind(base)
    # Inventory names carry no extension: drop the source file's
    # extension (matched case-insensitively, the name's own case kept).
    low_base = base.lower()
    if low_base.endswith(".lsl"):
        inv_name = base.removesuffix(".lsl")
    elif low_base.endswith(".luau"):
        inv_name = base.removesuffix(".luau")
    elif low_base.endswith(".lua"):
        inv_name = base.removesuffix(".lua")
    else:
        inv_name = base

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            _, prim = _resolve_prim_or_die(objs, prim_ref)
            existing = next(
                (it for it in prim["inventory"] if it.get("name", "").lower() == inv_name.lower()),
                None,
            )
            if existing is not None:
                params: dict[str, Any] = {
                    "prim_id": prim["id"],
                    "item_id": existing["item_id"],
                    "content": content,
                }
                if vm:
                    params["vm"] = vm
                if running is not None:
                    params["running"] = running
                r = await _save_with_verify(s, prim["id"], existing["item_id"], params, content, obj,
                                            save_timeout=save_timeout)
                return {"action": "updated", "item_id": existing["item_id"], **r}

            # Create the item first.
            cparams: dict[str, Any] = {
                "prim_id": prim["id"],
                "name": inv_name,
                "type": item_type,
            }
            if item_type == "script":
                cparams["vm"] = vm or default_vm or "lsl2"
            # Snapshot before creating: validates the create response and
            # feeds the diff-based workaround below.
            before_ids = {it["item_id"] for it in prim["inventory"]}
            created: dict | None = None
            create_err: ViewerRPCError | None = None
            try:
                created = await s.call("object.item.create", cparams, timeout=save_timeout)
                # The viewer's post-creation inventory check is unreliable in
                # BOTH directions (see NOTES.md): besides the systematic
                # "Item was not found in updated inventory" race, it has been
                # observed to return a PRE-EXISTING unrelated item as the
                # result (official 26.5.0, 2026-11-19). An id present in our
                # pre-create snapshot cannot be the new item — fall through to
                # the diff-based search rather than overwrite that item.
                if created.get("item_id") in before_ids:
                    click.echo(
                        "warning: create response referenced a pre-existing item; "
                        "re-identifying via inventory diff",
                        err=True,
                    )
                    created = None
            except ViewerRPCError as e:
                # The documented race: the item is created in-world but the
                # viewer's post-creation check fails. Detect the new item by
                # diffing inventories, with retries.
                create_err = e
            if created is None:
                for _ in range(20):  # up to ~20 s
                    after = await O.fetch_published(s, timeout=obj["timeout"])
                    try:
                        _, prim_now = _resolve_prim_or_die(after, prim_ref)
                    except click.ClickException:
                        raise
                    new_items = [
                        it for it in prim_now["inventory"] if it["item_id"] not in before_ids
                    ]
                    # Only accept a candidate whose name is inv_name or a sim
                    # duplicate-rename of it. If the viewer's inventory snapshot
                    # was stale/empty, before_ids misses existing items and the
                    # diff would report them as "new" — accepting the first such
                    # item would overwrite an UNRELATED item with the uploaded
                    # content (observed live 2026-11-19). Keep polling instead.
                    cands = [
                        it for it in new_items if _is_sim_rename(it.get("name", ""), inv_name)
                    ]
                    if cands:
                        created = {
                            "item_id": cands[0]["item_id"],
                            "name": cands[0].get("name", inv_name),
                        }
                        break
                    await anyio.sleep(1.0)
                if created is None:
                    if create_err is not None:
                        raise create_err
                    raise click.ClickException(
                        f"item {inv_name!r} was created but could not be identified in "
                        f"the prim's inventory; check for a new item there and retry"
                    )
            item_id = created["item_id"]
            actual_name = created.get("name", inv_name)
            # Upload content after creation for both types. (item.create's
            # `text` param is not reliably honoured by sim-side cap handlers,
            # which can leave an empty notecard; content.save always works.)
            sparams: dict[str, Any] = {
                "prim_id": prim["id"],
                "item_id": item_id,
                "content": content,
            }
            if vm:
                sparams["vm"] = vm
            if running is not None:
                sparams["running"] = running
            r = await _save_with_verify(s, prim["id"], item_id, sparams, content, obj,
                                        save_timeout=save_timeout)
            return {"action": "created+updated", "item_id": item_id, "name": actual_name, **r}

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return

    click.echo(f"{p['action']}: item {p.get('item_id')}")
    if p.get("name") and p.get("name") != inv_name:
        click.echo(f"  (simulator renamed it to {p['name']!r})")
    if p.get("note"):
        # Warnings (e.g. unconfirmed compile) go to stderr; exit code still
        # reflects whether the requested change was made.
        click.echo(f"warning: {p['note']}", err=True)
    elif "compiled" in p:
        click.echo(f"  compiled: {'yes' if p['compiled'] else 'no'}")
        for d in p.get("diagnostics") or []:
            click.echo(
                f"  {d.get('level', '?')} line {d.get('row', '?')}: {d.get('message', '')}",
                err=True,
            )
        if not p["compiled"]:
            raise SystemExit(1)


def _is_sim_rename(candidate: str, wanted: str) -> bool:
    """True if candidate is wanted or a sim duplicate-rename of it.

    The simulator renames items with duplicate names by appending a counter
    (e.g. 'ground-script' -> 'ground-script 1'). Used to identify the item
    just created when diffing inventories, so an unrelated item is never
    mistaken for the new one.
    """
    c = candidate.strip()
    w = wanted.strip()
    if not w:
        return False
    if c.lower() == w.lower():
        return True
    prefix = w + " "
    if c.lower().startswith(prefix.lower()):
        return c[len(prefix):].isdigit()
    return False


async def _save_with_verify(s: ViewerSession, prim_id: str, item_id: str, params: dict, content: str,
                            obj: Obj, save_timeout: float = SAVE_TIMEOUT) -> dict:
    """object.content.save with a read-back fallback.

    On some viewer paths (seen with worn attachments) the upload completes but
    the viewer's compile-wait never responds, so the call times out even though
    the content is saved. Verify by reading the item back before failing.
    """
    try:
        return await s.call("object.content.save", params=params, timeout=save_timeout)
    except ViewerRPCError as e:
        if e.code != -32001:  # only timeouts are worth verifying
            raise
        rb = await s.call(
            "object.content.get",
            {"prim_id": prim_id, "item_id": item_id},
            timeout=GET_TIMEOUT,
        )
        if rb.get("content") == content:
            return {
                "success": True,
                "compiled": None,
                "note": "viewer did not confirm compilation; verified by read-back",
            }
        raise


# ------------------------------------------------------------------- scripts


def _set_running_cmd(obj: Obj, item_ref: str, running: bool, wait_update: bool) -> None:
    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            o, prim, item = _resolve_item_or_die(objs, item_ref)
            r = await s.call(
                "object.script.set_running",
                {"prim_id": prim["id"], "item_id": item["item_id"], "running": running},
                timeout=obj["timeout"],
            )
            result = {**r, "item_id": item["item_id"], "object_id": o["object_id"]}
            if wait_update:
                # Confirmation arrives as an object.update (inventory replacement
                # carrying the new running state); wait for one, then re-check.
                deadline = time.monotonic() + 15.0
                seen = False
                while time.monotonic() < deadline and not seen:
                    for _, m, p in s.notifications:
                        if m == "object.update" and p and p.get("object_id") == o["object_id"]:
                            seen = True
                    if not seen:
                        await anyio.sleep(0.5)
                objs2 = await O.fetch_published(s, timeout=obj["timeout"])
                try:
                    _, prim2, item2 = _resolve_item_or_die(objs2, f"{prim['id']}:{item['item_id']}")
                    result["confirmed"] = seen
                    result["running_now"] = bool(item2.get("running"))
                except click.ClickException:
                    result["confirmed"] = seen
                if not seen:
                    result["note"] = "no object.update received within 15s"
            return result

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    verb = "start" if running else "stop"
    click.echo(f"{verb} dispatched for {p.get('item_id')}")
    if "running_now" in p:
        state = "running" if p["running_now"] else "stopped"
        click.echo(f"  now: {state}" + ("" if p.get("confirmed") else " (no update observed)"))


@cli.command("start")
@click.argument("item_ref")
@click.option("--wait-update", is_flag=True, help="Wait for the confirming object.update (~15 s).")
@click.pass_obj
def start(obj: Obj, item_ref: str, wait_update: bool) -> None:
    """Start a script (requires modify permission)."""
    _set_running_cmd(obj, item_ref, True, wait_update)


@cli.command("stop")
@click.argument("item_ref")
@click.option("--wait-update", is_flag=True, help="Wait for the confirming object.update (~15 s).")
@click.pass_obj
def stop(obj: Obj, item_ref: str, wait_update: bool) -> None:
    """Stop a script (requires modify permission)."""
    _set_running_cmd(obj, item_ref, False, wait_update)


@cli.command("reset")
@click.argument("item_ref")
@click.pass_obj
def reset(obj: Obj, item_ref: str) -> None:
    """Reset a script to its default state (requires modify permission)."""

    async def run() -> dict:
        async with _session(obj) as s:
            objs = await O.fetch_published(s, timeout=obj["timeout"])
            _, prim, item = _resolve_item_or_die(objs, item_ref)
            r = await s.call(
                "object.script.reset",
                {"prim_id": prim["id"], "item_id": item["item_id"]},
                timeout=obj["timeout"],
            )
            return {**r, "item_id": item["item_id"]}

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    click.echo(f"reset dispatched for {p.get('item_id')}")


# ---------------------------------------------------------------------- tail


class TailKind(Enum):
    """Event kinds `slsync tail` can render.

    The classifier is TOTAL: every possible wire frame maps to exactly one
    kind, so every line tail --raw / --trace prints is classifiable (and
    colourable). Kinds with distinct purposes stay distinct even when they
    share a colour (e.g. call vs call_in); each kind maps to exactly one
    colour (TAIL_COLORS).
    """

    # World events (script console): the default --kinds set.
    OWNER_SAY = "owner_say"  # runtime.debug, channel=owner_say
    DEBUG = "debug"  # runtime.debug, other channels
    ERROR = "error"  # runtime.error (LSL and Luau alike)
    # System notifications: session plumbing (session.ok, our disconnect),
    # object/script lifecycle (update, compiled, publish, unpublish), unknown.
    SYSTEM = "system"
    # Call traffic: requests and responses, both directions — distinct kind
    # per direction, same colour per role.
    CALL = "call"  # a request WE send
    CALL_IN = "call_in"  # a request the viewer sends us
    RESPONSE_OK = "response_ok"  # an inbound response with result
    RESPONSE_OUT_OK = "response_out_ok"  # an outbound response with result
    RESPONSE_ERROR = "response_error"  # an inbound response with error
    RESPONSE_OUT_ERROR = "response_out_error"  # an outbound response with error
    # Protocol errors: the frame is not what the protocol says it is.
    MALFORMED = "malformed"  # not valid JSON
    INVALID = "invalid"  # valid JSON, not a well-formed JSON-RPC frame
    INVALID_RESPONSE = "invalid_response"  # a response with neither result nor error


# All kinds tail can render; default is the console-relevant ones.
TAIL_KINDS = tuple(k.value for k in TailKind)
DEFAULT_TAIL_KINDS = (
    TailKind.OWNER_SAY.value,
    TailKind.DEBUG.value,
    TailKind.ERROR.value,
)

# Kind -> basic-ANSI colour (16 colours only, so the terminal's own palette
# applies and stays tweakable): the single home for all tail colour
# decisions.
TAIL_COLORS: dict[TailKind, str] = {
    TailKind.OWNER_SAY: "33",  # yellow, mirrors the viewer console
    TailKind.DEBUG: "31",  # red
    TailKind.ERROR: "31",  # red
    TailKind.SYSTEM: "90",  # grey: plumbing/lifecycle, not script output
    TailKind.CALL: "36",  # cyan: calls are the interesting protocol traffic
    TailKind.CALL_IN: "36",
    TailKind.RESPONSE_OK: "32",  # green: success
    TailKind.RESPONSE_OUT_OK: "32",
    TailKind.RESPONSE_ERROR: "31",  # red: failure
    TailKind.RESPONSE_OUT_ERROR: "31",
    TailKind.MALFORMED: "41;97",  # white on red: protocol broken
    TailKind.INVALID: "41;97",
    TailKind.INVALID_RESPONSE: "41;97",
}


def _classify_tail_frame(direction: Direction, frame_parsed: dict | None) -> TailKind:
    """Classify one wire frame as a tail kind.

    TOTAL: every frame maps to a kind, never None. World events classify by
    notification method (runtime.debug splits on channel=owner_say; all
    runtime.error share one kind). Everything else classifies by JSON-RPC
    shape plus direction: requests -> call/call_in, responses ->
    response_ok/response_error (response_out_* for our side), other
    notifications -> system, structurally broken frames ->
    malformed/invalid/invalid_response.
    """
    if frame_parsed is None:
        return TailKind.MALFORMED
    method = frame_parsed.get("method")
    has_method = isinstance(method, str)
    has_id = "id" in frame_parsed
    has_result = "result" in frame_parsed
    has_error = frame_parsed.get("error") is not None
    if has_id and not has_method:
        # A response (either direction).
        if has_result:
            return TailKind.RESPONSE_OUT_OK if direction is Direction.OUT else TailKind.RESPONSE_OK
        if has_error:
            return TailKind.RESPONSE_OUT_ERROR if direction is Direction.OUT else TailKind.RESPONSE_ERROR
        return TailKind.INVALID_RESPONSE
    if not has_method:
        return TailKind.INVALID  # JSON, but neither a request nor a response
    if has_result or has_error:
        return TailKind.INVALID  # a request carrying result/error: spec-illegal
    if has_id:
        return TailKind.CALL if direction is Direction.OUT else TailKind.CALL_IN
    # A notification.
    if direction is Direction.OUT:
        return TailKind.SYSTEM  # ours: session.disconnect
    if method == "runtime.debug":
        params = frame_parsed.get("params") or {}
        # Viewer-console colour split: owner_say yellow, other debug red.
        return TailKind.OWNER_SAY if params.get("channel") == "owner_say" else TailKind.DEBUG
    if method == "runtime.error":
        return TailKind.ERROR
    return TailKind.SYSTEM  # session.ok, update, compiled, publish, unpublish, unknown


def _tail_jsonl_event(kind: TailKind, frame_raw: str, frame_parsed: dict | None) -> dict:
    """The jsonl-mode record for a classified frame (caller adds ts)."""
    if kind is TailKind.MALFORMED:
        return {"kind": kind.value, "raw": frame_raw}
    if kind in (TailKind.OWNER_SAY, TailKind.DEBUG, TailKind.ERROR):
        return {"kind": kind.value, **(frame_parsed.get("params") or {})}
    if kind is TailKind.SYSTEM:
        # the kind alone no longer identifies the event: carry the method
        return {
            "kind": kind.value,
            "method": frame_parsed["method"],
            **(frame_parsed.get("params") or {}),
        }
    # Call traffic and invalid frames: the frame itself is the payload.
    return {"kind": kind.value, **frame_parsed}


def _use_color(stream: object = sys.stdout) -> bool:
    """ANSI colours only on a terminal, and never when NO_COLOR is set."""
    return stream.isatty() and os.environ.get("NO_COLOR") is None


def _paint(text: str, code: str, color: bool) -> str:
    return f"\x1b[{code}m{text}\x1b[0m" if color else text


def _paint_raw_line(
    direction: Direction, frame_raw: str, frame_parsed: dict | None, color: bool
) -> str:
    """A raw/trace line: timestamped [HH:MM:SS.mmm in ]/[out] marker + raw frame, coloured by kind."""
    line = format_raw_frame(direction, frame_raw)
    if not color:
        return line
    return _paint(line, TAIL_COLORS[_classify_tail_frame(direction, frame_parsed)], color)


def _raw_frame_printer(to_stderr: bool = False):
    """Build the on_frame callback printing raw frames (--trace / tail --raw).

    Terminal-only colouring: redirected captures stay byte-identical.
    """

    def printer(direction: Direction, frame_raw: str, frame_parsed: dict | None) -> None:
        stream = sys.stderr if to_stderr else sys.stdout
        click.echo(
            _paint_raw_line(direction, frame_raw, frame_parsed, color=_use_color(stream)),
            err=to_stderr,
        )

    return printer


def _fmt_tail_line(
    kind: TailKind, frame_raw: str, frame_parsed: dict | None, color: bool = False
) -> str:
    ts = time.strftime("%H:%M:%S")
    params = {}
    if frame_parsed is not None:
        params = frame_parsed.get("params") or {}
    if kind in (TailKind.OWNER_SAY, TailKind.DEBUG):
        # Viewer-console style: [HH:MM:SS] ObjectName: message
        line = f"[{ts}] {params.get('object_name', '?')}: {params.get('message', '')}"
    elif kind is TailKind.ERROR:
        line = (
            f"[{ts}] ERR  {params.get('object_name', '?')} "
            f"line {params.get('line', 0)}: {params.get('error', params.get('message', ''))}"
        )
        for frame in (params.get("stack") or [])[1:]:
            line += f"\n       at {frame}"
    elif kind is TailKind.SYSTEM:
        # System notifications print just the method.
        line = f"[{ts}] {frame_parsed['method']}"
    elif kind in (TailKind.CALL, TailKind.CALL_IN):
        arrow = "->" if kind is TailKind.CALL else "<-"
        line = f"[{ts}] CALL {arrow}  {frame_parsed['method']} (id {frame_parsed.get('id')})"
    elif kind in (TailKind.RESPONSE_OK, TailKind.RESPONSE_OUT_OK):
        arrow = "->" if kind is TailKind.RESPONSE_OUT_OK else "<-"
        line = f"[{ts}] RESP {arrow}  id {frame_parsed.get('id')} ok"
    elif kind in (TailKind.RESPONSE_ERROR, TailKind.RESPONSE_OUT_ERROR):
        arrow = "->" if kind is TailKind.RESPONSE_OUT_ERROR else "<-"
        err = frame_parsed.get("error") or {}
        line = (
            f"[{ts}] RESP {arrow}  id {frame_parsed.get('id')} "
            f"error ({err.get('code')}: {err.get('message', '')})"
        )
    elif kind in (TailKind.MALFORMED, TailKind.INVALID):
        # Wire garbage: one-line snippet of the raw frame.
        snippet = " ".join(frame_raw.split())
        if len(snippet) > 120:
            snippet = snippet[:120] + "..."
        line = f"[{ts}] BAD  {snippet}"
    elif kind is TailKind.INVALID_RESPONSE:
        line = f"[{ts}] BAD  response id {frame_parsed.get('id')} (no result or error)"
    else:
        line = f"[{ts}] {kind.value} {json.dumps(frame_parsed)}"
    # Colour comes from TAIL_COLORS only: no per-branch colour logic here.
    return _paint(line, TAIL_COLORS[kind], color)


@cli.command("tail")
@click.option("--object", "object_ref", default=None, help="Only events for this object (UUID or name). Ignored with --raw.")
@click.option(
    "--kinds",
    default=",".join(DEFAULT_TAIL_KINDS),
    show_default=True,
    help=f"Comma-separated subset of: {','.join(TAIL_KINDS)}. Ignored with --raw.",
)
@click.option("--jsonl", is_flag=True, help="Emit one JSON object per line on stdout (agent mode).")
@click.option(
    "--raw",
    is_flag=True,
    help="Print every wire frame of THIS connection exactly as received/sent, "
    "[HH:MM:SS.mmm in ]/[out]-prefixed (handshake + own calls), plus ALL broadcast "
    "notifications from any source. Sibling connections' request/response pairs "
    "are NOT visible (they go only to that connection). Protocol debugging. "
    "Ignores --kinds/--jsonl/--object.",
)
@click.option(
    "--all",
    "all_kinds",
    is_flag=True,
    help="Show every kind, incl. system events (alias for --kinds=debug,error,update,compiled,publish,unpublish).",
)
@click.pass_obj
def tail(obj: Obj, object_ref: str | None, kinds: str, jsonl: bool, raw: bool,
         all_kinds: bool) -> None:
    """Stream events from the viewer's editor WebSocket until Ctrl-C.

    The viewer broadcasts notifications to ALL connected clients, so this
    connection passively receives script output (llOwnerSay/print →
    runtime.debug, faults → runtime.error) and object lifecycle events for
    every explored object — no subscription needed. Keeping a tail running
    also means the viewer's "Explore in IDE" button publishes directly
    instead of trying to launch an external editor.

    Display modes:
      (default)  human-readable, viewer-console style: [HH:MM:SS] ObjectName: message
      --jsonl    one JSON object per line on stdout (status → stderr); agent mode
      --raw      every wire frame as received/sent; protocol debugging

    Kinds (default: owner_say,debug,error): the script console (owner_say,
    debug, error), system (session.ok, update, compiled, publish, unpublish,
    unknown notifications, our disconnect), call traffic (call/call_in,
    response_ok/response_error, response_out_*), and protocol errors
    (malformed: non-JSON, invalid: JSON that is not JSON-RPC,
    invalid_response: response without result or error). Only console kinds
    and system's update/publish/unpublish carry an object id (--object
    filtering); all other kinds pass it. --all shows every kind.

    Colours (terminal only; NO_COLOR disables; basic ANSI only, so the
    terminal's own palette applies): owner_say yellow, debug/error red,
    calls cyan, successful responses green, system grey, protocol errors
    white on red. Colours are 1:1 with kind (TAIL_COLORS); --raw and --trace
    colour every line by kind too. Mirrors the viewer's console colouring.

    Examples:
      slsync tail                          # watch script output of explored objects
      slsync tail --object "TH AO"         # one object, by name or UUID
      slsync tail --all                    # everything, incl. system events
      slsync tail --jsonl > events.jsonl & # agent: capture in background
    """
    if raw and jsonl:
        raise click.ClickException("--raw and --jsonl are mutually exclusive")
    kind_set = {k.strip() for k in kinds.split(",") if k.strip()}
    bad = kind_set - set(TAIL_KINDS)
    if bad:
        raise click.ClickException(f"unknown kinds: {', '.join(sorted(bad))}")
    if all_kinds:
        kind_set = set(TAIL_KINDS)

    def make_session() -> ViewerSession:
        s = _session(obj)

        if raw:
            # Overlays any --trace hook: with --raw, the frames go to stdout.
            s.on_frame = _raw_frame_printer(to_stderr=False)
            return s

        trace_hook = s.on_frame  # --trace, if given: keep it firing (stderr)

        def on_frame(direction: Direction, frame_raw: str, frame_parsed: dict | None) -> None:
            if trace_hook is not None:
                trace_hook(direction, frame_raw, frame_parsed)
            kind = _classify_tail_frame(direction, frame_parsed)
            if kind.value not in kind_set:
                return
            # Only these kinds carry an object id for --object filtering;
            # all other kinds pass the filter.
            oid = None
            if kind in (TailKind.OWNER_SAY, TailKind.DEBUG, TailKind.ERROR):
                oid = (frame_parsed.get("params") or {}).get("object_id")
            elif kind is TailKind.SYSTEM:
                method = frame_parsed["method"]
                params = frame_parsed.get("params") or {}
                if method == "object.publish":  # id is nested under params["object"]
                    oid = (params.get("object") or {}).get("object_id")
                elif method in ("object.update", "object.unpublish"):
                    oid = params.get("object_id")
            if obj_id_filter[0] and oid is not None and oid != obj_id_filter[0]:
                return
            if jsonl:
                click.echo(
                    json.dumps({"ts": time.time(), **_tail_jsonl_event(kind, frame_raw, frame_parsed)}),
                    err=False,
                )
            else:
                click.echo(_fmt_tail_line(kind, frame_raw, frame_parsed, color=_use_color()))

        s.on_frame = on_frame
        return s

    obj_id_filter: list[str | None] = [None]

    async def run() -> int:
        s = make_session()
        await s.connect()
        try:
            if object_ref and not raw:
                objs = await O.fetch_published(s, timeout=obj["timeout"])
                try:
                    target = O.find_object(objs, object_ref)
                except O.AddressError as e:
                    raise click.ClickException(str(e)) from e
                obj_id_filter[0] = target["object_id"]
            click.echo(
                "tail: connected; mode="
                + ("raw" if raw else f"kinds={','.join(sorted(kind_set))}")
                + (f" object={obj_id_filter[0]}" if obj_id_filter[0] else "")
                + " — Ctrl-C to stop",
                err=True,
            )
            while True:
                await anyio.sleep(3600)  # keep the task alive; events arrive via callback
        finally:
            await s.close()
        return 0

    try:
        _execute(obj, run)
    except KeyboardInterrupt:
        click.echo("\ntail: stopped", err=True)


# ------------------------------------------------------------------- commands


@cli.group("commands")
def commands_group() -> None:
    """Run viewer commands (teleport, camera focus, save-back, ...)."""


@commands_group.command("list")
@click.pass_obj
def commands_list(obj: Obj) -> None:
    """List the commands the viewer supports, with their parameters."""

    async def run() -> dict:
        async with _session(obj) as s:
            return await s.call("command.list", timeout=obj["timeout"])

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    for c in p.get("commands") or []:
        click.echo(f"{c['command']}")
        if c.get("description"):
            click.echo(f"    {c['description']}")
        for pname, info in (c.get("params") or {}).items():
            req = "required" if info.get("required") else "optional"
            desc = f" — {info['description']}" if info.get("description") else ""
            click.echo(f"    --{pname.replace('_', '-')} <{info.get('type', '?')}> ({req}){desc}")


def _parse_param(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


@commands_group.command("run")
@click.argument("command_id")
@click.option(
    "--param",
    multiple=True,
    metavar="KEY=VALUE",
    help="Command parameter (repeatable). VALUE is JSON-parsed when possible.",
)
@click.option("--json-params", default=None, help="Full params object as a JSON string.")
@click.pass_obj
def commands_run(obj: Obj, command_id: str, param: tuple[str, ...], json_params: str | None) -> None:
    """Run a viewer command, e.g. 'commands run viewer.teleport --param object_id=...'."""
    params: dict[str, Any] = {}
    if json_params:
        try:
            params.update(json.loads(json_params))
        except json.JSONDecodeError as e:
            raise click.ClickException(f"invalid --json-params: {e}") from e
    for p in param:
        if "=" not in p:
            raise click.ClickException(f"--param expects KEY=VALUE, got {p!r}")
        k, v = p.split("=", 1)
        params[k] = _parse_param(v)

    async def run() -> dict:
        async with _session(obj) as s:
            if not (s.handshake and s.handshake.features.get("commands")):
                raise ViewerError("viewer did not advertise the 'commands' feature")
            return await s.call(
                "command.execute", {"command": command_id, "params": params}, timeout=obj["timeout"]
            )

    p = _execute(obj, run)
    if obj["json"]:
        _emit_json(p)
        return
    click.echo(f"{command_id}: {'ok' if p.get('success') else 'FAILED'}")
    if p.get("result") is not None:
        click.echo(json.dumps(p["result"], indent=2))
    if not p.get("success"):
        raise SystemExit(1)


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
