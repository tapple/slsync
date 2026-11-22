"""Helpers for working with published object trees from `object.list`.

The protocol is stateless-friendly: `object.list` returns *all* currently
explored objects with their full inventories, so every command can fetch it
fresh. These helpers locate objects/prims/items by UUID or by human-readable
name paths and render trees for display.

Address forms accepted by resolve_item():
  <item_uuid>                     search all explored objects
  <prim_uuid>:<item_uuid>         canonical form
  <object_name>/<item_name>       by name (root prim inventory)
  <object_name>/<child>/<item>    via a linked child prim
  <object_uuid>/<child_uuid>/<item_uuid>
  ...any mix of uuids and names in the path segments.
"""

from __future__ import annotations

import re
from typing import Any

from .session import ViewerSession

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)


class AddressError(Exception):
    """An address could not be resolved to a unique object/prim/item."""


def is_uuid(s: str) -> bool:
    return bool(UUID_RE.match(s))


# ------------------------------------------------------------------ fetching


async def fetch_published(session: ViewerSession, timeout: float = 30.0) -> list[dict]:
    """Return all currently explored objects (full trees)."""
    r = await session.call("object.list", timeout=timeout)
    return list(r.get("objects", []))


def require_explored(objects: list[dict]) -> None:
    if not objects:
        raise AddressError(
            "no objects are currently explored. Start one with:\n"
            "  slsync publish <object_uuid>\n"
            "(or use 'Explore in IDE' in the viewer UI)"
        )


# ------------------------------------------------------------------ lookup


def _match(ref: str, candidates: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Filter (id, name) candidates by uuid or (case-insensitive) name."""
    if is_uuid(ref):
        return [c for c in candidates if c[0].lower() == ref.lower()]
    return [c for c in candidates if c[1].lower() == ref.lower()]


def find_object(objects: list[dict], ref: str) -> dict:
    """Find an explored object by uuid or name."""
    require_explored(objects)
    hits = _match(ref, [(o["object_id"], o.get("object_name", "")) for o in objects])
    if not hits:
        known = ", ".join(sorted(o.get("object_name", "?") for o in objects))
        raise AddressError(f"no explored object matches {ref!r} (explored: {known})")
    if len(hits) > 1:
        raise AddressError(f"ambiguous object reference {ref!r}")
    return next(o for o in objects if o["object_id"] == hits[0][0])


def find_prim(obj: dict, ref: str | None = None) -> dict:
    """Find the root or a linked child prim of an explored object.

    Returns {'id', 'name', 'inventory'}. With ref=None the root prim is
    returned; otherwise ref may be a uuid or name of any prim in the linkset.
    """
    cands = _all_prims(obj)
    if ref is None:
        return cands[0]
    hits = _match(ref, [(c["id"], c["name"]) for c in cands])
    if not hits:
        names = [c["name"] for c in cands]
        raise AddressError(
            f"no prim matches {ref!r} in object {obj.get('object_name')!r} (prims: {', '.join(names)})"
        )
    if len(hits) > 1:
        raise AddressError(f"ambiguous prim reference {ref!r}")
    return next(c for c in cands if c["id"] == hits[0][0])


def find_item(inventory: list[dict], ref: str) -> dict:
    """Find an inventory item by uuid or name."""
    hits = _match(ref, [(it["item_id"], it.get("name", "")) for it in inventory])
    if not hits:
        names = ", ".join(sorted(it.get("name", "?") for it in inventory)) or "(empty)"
        raise AddressError(f"no item matches {ref!r} (items: {names})")
    if len(hits) > 1:
        raise AddressError(f"ambiguous item reference {ref!r}")
    return next(it for it in inventory if it["item_id"] == hits[0][0])


def resolve_item(session_objects: list[dict], address: str) -> tuple[dict, dict, dict]:
    """Resolve an address string to (object, prim, item).

    See module docstring for accepted forms.
    """
    require_explored(session_objects)
    address = address.strip()
    if not address:
        raise AddressError("empty address")

    if ":" in address:
        prim_ref, item_ref = address.split(":", 1)
        parts = [p for p in prim_ref.split("/") if p]
        # Canonical "<prim_uuid>:<item_uuid>": the prim may live in any object.
        if len(parts) == 1 and is_uuid(prim_ref):
            obj, prim = _find_prim_anywhere(session_objects, prim_ref)
        else:
            # Path form: first segment is the object, rest resolve inside it.
            obj = find_object(session_objects, parts[0])
            prim = find_prim(obj, "/".join(parts[1:]) or None)
        item = find_item(prim["inventory"], item_ref)
        return obj, prim, item

    parts = [p for p in address.split("/") if p]
    if len(parts) == 1:
        # Bare item ref: search every explored object's inventories.
        ref = parts[0]
        hits: list[tuple[dict, dict, dict]] = []
        for obj in session_objects:
            for prim in _all_prims(obj):
                try:
                    item = find_item(prim["inventory"], ref)
                except AddressError:
                    continue
                hits.append((obj, prim, item))
        if not hits:
            raise AddressError(
                f"no item matches {ref!r} in any explored object "
                "(use <object>/<item> or <prim_uuid>:<item_uuid>)"
            )
        if len(hits) > 1:
            where = "; ".join(
                f"{o.get('object_name')} / {p['name']} / {i.get('name')}" for o, p, i in hits
            )
            raise AddressError(f"item {ref!r} is ambiguous (found in: {where})")
        return hits[0]

    obj = find_object(session_objects, parts[0])
    prim_ref = "/".join(parts[1:-1]) if len(parts) > 2 else None
    # A single uuid child segment resolves within the object first, then in any.
    if prim_ref and len(parts[1:-1]) == 1 and is_uuid(prim_ref):
        try:
            prim = find_prim(obj, prim_ref)
        except AddressError:
            obj, prim = _find_prim_anywhere(session_objects, prim_ref)
    else:
        prim = find_prim(obj, prim_ref)
    item = find_item(prim["inventory"], parts[-1])
    return obj, prim, item


def _all_prims(obj: dict) -> list[dict]:
    root = {"id": obj["object_id"], "name": obj.get("object_name", ""), "inventory": list(obj.get("inventory", []))}
    children = [
        {"id": lo["link_id"], "name": lo.get("link_name", ""), "inventory": list(lo.get("inventory", []))}
        for lo in obj.get("linked_objects") or []
    ]
    return [root] + children


def display_name(item: dict) -> str:
    """Synthesise a file name for an item (display only, per protocol doc)."""
    name = item.get("name", "unnamed")
    if item.get("type") == "script":
        if item.get("subtype") == 1 or item.get("vm") == "luau":
            return f"{name}.luau"
        return f"{name}.lsl"
    return name


_display_name = display_name  # backwards-compatible alias


def _find_prim_anywhere(objects: list[dict], prim_ref: str) -> tuple[dict, dict]:
    """Find a prim (by uuid or name) inside any explored object."""
    for obj in objects:
        for prim in _all_prims(obj):
            if is_uuid(prim_ref):
                if prim["id"].lower() == prim_ref.lower():
                    return obj, prim
            elif prim["name"].lower() == prim_ref.lower():
                return obj, prim
    names = sorted({p["name"] for o in objects for p in _all_prims(o)})
    raise AddressError(f"no prim matches {prim_ref!r} (prims: {', '.join(names) or '(none)'})")


# ------------------------------------------------------------------ display

# Permission display for `ls`. The editor server transmits ONLY the owner
# and next-owner masks (object.list / object.publish payloads carry no
# base/group/everyone categories), so those cannot be shown. The four flag
# columns follow the viewer's permissions panel (Move/Modify/Copy/Transfer;
# see LLPermissions in the viewer and the wiki's llGetInventoryPermMask
# page). Bit values: PERM_MOVE 0x80000, PERM_MODIFY 0x4000, PERM_COPY
# 0x8000, PERM_TRANSFER 0x2000.
LS_PERM_BITS = (
    ("M", 0x80000),  # move
    ("M", 0x4000),   # modify
    ("C", 0x8000),   # copy
    ("T", 0x2000),   # transfer
)

LS_PERMS_LEGEND = (
    "perms: O/N = owner/next-owner masks; columns = move modify copy transfer "
    "(blank = not granted)"
)

NULL_UUID = "00000000-0000-0000-0000-000000000000"


def _perm_token(mask: int) -> str:
    return "".join(letter if mask & bit else " " for letter, bit in LS_PERM_BITS)


def perm_field(perms: dict | None) -> str:
    """Render a permissions dict as 'O:<4> N:<4>' ('-' when absent)."""
    if not perms:
        return "-"
    return f"O:{_perm_token(perms.get('owner') or 0)} N:{_perm_token(perms.get('next_owner') or 0)}"


def _item_row(indent: str, it: dict) -> tuple[str, str, str, str, str]:
    """(name, type, vm, state, perms) table row for one inventory item."""
    if it.get("type") == "script":
        vm = it.get("vm") or "?"
        state = "FAULTED" if it.get("faulted") else ("running" if it.get("running") else "stopped")
    else:
        vm = "-"
        state = "-"
    return (
        indent + it.get("name", "?"),
        it.get("type", "?"),
        vm,
        state,
        perm_field(it.get("permissions")),
    )


def ls_table(objs: list[dict], scripts_only: bool = False) -> str:
    """Unix-style table for `ls` over explored objects.

    Columns: name, type, vm, running state (scripts), owner/next-owner
    permission masks. Object and prim section headers carry their own
    permission fields plus (for objects) a region/owner/save-back detail
    line. Item ids are not shown (use --json); names are the addressing form.
    """
    rows: list[str | tuple[str, str, str, str, str]] = []

    def items_of(container: dict) -> list[dict]:
        its = list(container.get("inventory", []))
        if scripts_only:
            its = [it for it in its if it.get("type") == "script"]
        return its

    for o in objs:
        rows.append(f"OBJECT {o.get('object_name', '?')}   {perm_field(o.get('permissions'))}".rstrip())
        detail = []
        if o.get("region"):
            detail.append(f"region: {o['region']}")
        owner = o.get("owner_id")
        if owner and owner != NULL_UUID:
            detail.append(f"owner: {owner}")
        if o.get("can_save_back") is not None:
            detail.append(f"save-back: {'yes' if o['can_save_back'] else 'no'}")
        if detail:
            rows.append("   " + "  ".join(detail))
        for it in items_of(o):
            rows.append(_item_row("  ", it))
        for lo in o.get("linked_objects") or []:
            rows.append(
                f"PRIM   {lo.get('link_name', '?')}   {perm_field(lo.get('permissions'))}".rstrip()
            )
            for it in items_of(lo):
                rows.append(_item_row("    ", it))

    data = [r for r in rows if isinstance(r, tuple)]
    widths = [max((len(r[i]) for r in data), default=0) for i in range(5)]
    lines = [
        LS_PERMS_LEGEND,
        "  ".join(h.ljust(w) for h, w in zip(("NAME", "TYPE", "VM", "STATE", "PERMS"), widths)).rstrip(),
    ]
    for r in rows:
        if isinstance(r, tuple):
            lines.append("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
        else:
            lines.append(r)
    return "\n".join(lines)


def scripts_only_view(objs: list[dict]) -> list[dict]:
    """Copy of the object trees with non-script items removed (--json --scripts)."""
    out = []
    for o in objs:
        o2 = dict(o)
        o2["inventory"] = [it for it in o.get("inventory", []) if it.get("type") == "script"]
        o2["linked_objects"] = [
            {**lo, "inventory": [it for it in lo.get("inventory", []) if it.get("type") == "script"]}
            for lo in o.get("linked_objects") or []
        ]
        out.append(o2)
    return out


def trim_to_prim(obj: dict, prim: dict) -> dict:
    """Object tree reduced to one prim: the root keeps its inventory and no
    children; a child keeps only its linked_objects entry and an empty
    root inventory."""
    out = {k: v for k, v in obj.items() if k not in ("inventory", "linked_objects")}
    if prim["id"] == obj["object_id"]:
        out["inventory"] = list(obj.get("inventory", []))
    else:
        out["inventory"] = []
        out["linked_objects"] = [
            lo for lo in obj.get("linked_objects") or [] if lo["link_id"] == prim["id"]
        ]
    return out


def item_line(item: dict, indent: str = "  ") -> str:
    bits = [item.get("name", "?")]
    meta = [item.get("type", "?")]
    if item.get("type") == "script":
        meta.append(f"vm={item.get('vm') or '?'}")
        meta.append("running" if item.get("running") else "stopped")
        if item.get("faulted"):
            meta.append("FAULTED")
    bits.append(f"({', '.join(meta)})")
    bits.append(f"[{item['item_id']}]")
    return f"{indent}{' '.join(bits)}"


def render_object(obj: dict) -> str:
    lines = [f"{obj.get('object_name', '?')} [{obj['object_id']}]"]
    if obj.get("region"):
        lines.append(f"   region: {obj['region']}")
    if obj.get("owner_id") and obj["owner_id"] != "00000000-0000-0000-0000-000000000000":
        lines.append(f"   owner:  {obj['owner_id']}")
    if obj.get("can_save_back") is not None:
        lines.append(f"   save-back available: {'yes' if obj['can_save_back'] else 'no'}")
    for it in obj.get("inventory", []):
        lines.append(item_line(it))
    for lo in obj.get("linked_objects") or []:
        lines.append(
            f"  -- child prim: {lo.get('link_name', '?')} (#{lo.get('link_number')}) [{lo['link_id']}]"
        )
        for it in lo.get("inventory", []):
            lines.append(item_line(it, indent="     "))
    return "\n".join(lines)
