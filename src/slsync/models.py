"""Spec-typed models for editor JSON-RPC wire shapes (pydantic).

Mirrors the TypeScript interfaces in external-editor-json-rpc.md so the
shape of what slsync caches/serves/sends is answerable from this file
alone. Models are bidirectional: model_validate parses wire dicts and
model_dump(mode="json") serializes back to wire-shaped values (the
planned path for sending changes).

Item — one inventory item of a prim:
  1. a prim's inventory is a list of these — ALL items, not a subset;
  2. every item-metadata field the wire transmits (id, name, type,
     description, permissions — owner + next-owner masks only);
  3. script-specific metadata is present on scripts, None on notecards
     (subtype, vm, running, faulted). There is NO compile state in the
     protocol: `faulted` (runtime fault) is the closest stored proxy for
     "crashed"; compilation results arrive inline in content.save
     responses or script.compiled notifications only;
  4. asset contents are NEVER here — content is object.content.get, a
     different primitive. (The viewer never transmits asset_id either.)

Strictness policy — strict on what the spec requires (required fields,
enum values, UUID shapes), lenient where the protocol is open:
  - extra="allow": a viewer release that adds a field must not break us;
  - ItemPermFlags uses boundary=KEEP: permission masks are opaque
    bitfields and the viewer transmits 0x7FFFFFFF (wiki PERM_ALL) in
    practice; known bits get names, unmodelled bits are retained
    (numeric suffix in the member name) and .value is always the full
    raw mask.
An enum value outside the spec (type/vm/subtype) is a protocol change:
validation fails; the engine treats a failed parse as a failed poll
(cache stays STALE, last_poll_error set).

One deliberate deviation from the spec's typing: the spec marks
description/permissions/creator_id optional, but the viewer transmits
them for every item (in-world every item has a creator, perm masks, and
a possibly-empty description; verified across evidence/*.log), so this
model REQUIRES them — an omission is treated as a protocol violation
(poll failure). Revise to optional if a viewer is ever seen omitting
them.

Wire -> model: UUIDs parse from hyphenated strings; perm masks parse
from ints. model_dump() returns UUID/enum/flag objects;
model_dump(mode="json") returns the wire-shaped values (strings/ints).
Note: ItemPermFlags is a plain Flag, not an IntFlag — members do NOT
compare equal to ints; compare via .value, or use `in` / & .
"""

from __future__ import annotations

import uuid
from enum import Flag, IntEnum, KEEP, Enum

from pydantic import BaseModel, ConfigDict

__all__ = [
    "ItemType",
    "ScriptLanguage",
    "ScriptVM",
    "ItemPermFlags",
    "ItemPermissions",
    "Item",
]


class ItemType(str, Enum):
    """Spec: type InventoryItemType = "script" | "notecard"."""

    SCRIPT = "script"
    NOTECARD = "notecard"


class ScriptLanguage(IntEnum):
    """Scripts only: the wire field `subtype` — language, from
    II_FLAGS_SUBTYPE_MASK per spec (0=LSL, 1=Luau)."""

    LSL = 0
    LUAU = 1


class ScriptVM(str, Enum):
    """Spec: type ScriptVM = "lsl2" | "mono" | "luau"."""

    LSL2 = "lsl2"
    MONO = "mono"
    LUAU = "luau"


class ItemPermFlags(Flag, boundary=KEEP):
    """Inventory permission mask bits.

    The editor server transmits ONLY owner + next-owner masks (no
    base/group/everyone categories). Known bits follow the viewer's
    permissions panel and the wiki's llGetInventoryPermMask page:
    PERM_MOVE 0x80000, PERM_MODIFY 0x4000, PERM_COPY 0x8000,
    PERM_TRANSFER 0x2000. Masks may carry unmodelled bits (the viewer
    sends 0x7FFFFFFF = wiki PERM_ALL in practice); boundary=KEEP
    retains them — see module docstring.
    """

    MOVE = 0x80000
    MODIFY = 0x4000
    COPY = 0x8000
    TRANSFER = 0x2000


class ItemPermissions(BaseModel):
    """Spec ItemPermissions: only owner and next_owner are transmitted."""

    model_config = ConfigDict(extra="allow")
    owner: ItemPermFlags
    next_owner: ItemPermFlags


class Item(BaseModel):
    """One inventory item of a prim (spec ObjectInventoryItem).

    Contract (why: see module docstring): a prim's inventory is a list
    of Item covering ALL its items; every item-metadata field the wire
    transmits is here, asset content is never here; script-only fields
    (subtype/vm/running/faulted) are None on notecards; no compile
    state exists in the protocol — `faulted` is the crash proxy.
    Unknown wire fields are retained (extra="allow").
    """

    model_config = ConfigDict(extra="allow")

    item_id: uuid.UUID
    name: str
    type: ItemType
    description: str
    subtype: ScriptLanguage | None = None  # scripts only: language
    vm: ScriptVM | None = None  # scripts only: lsl2|mono|luau
    running: bool | None = None  # scripts only
    faulted: bool | None = None  # scripts only: runtime fault (crashed)
    permissions: ItemPermissions
    creator_id: uuid.UUID
