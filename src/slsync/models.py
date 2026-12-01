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

Prim / Object — the inventory-tree wrappers (spec LinkedObject /
PublishedObject): an Object is a published linkset root; each Prim and
the Object itself carries its own name, permissions (same two-mask
shape as item permissions — ObjectPermissions is an alias of
ItemPermissions) and an inventory of Item; Object adds region, owner,
can_save_back and the list of child prims.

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

Observed viewer drift (evidence/*.log, pinned by tests):
  - `revision` (int, asset revision) is NOT in the spec: Alchemy 26.5.1
    sends it on every item (scripts AND notecards); official 26.5.1
    sends no revision at all. Viewer-version-dependent, not
    item-type-dependent. Modelled as optional.
  - `next_owner` (item and object/prim permissions): the spec marks it
    required, but the viewer omits it in practice — object-level, prim
    level, item level — and state-dependently (the same prim with the
    same non-zero mask carried next_owner in one Alchemy capture and not
    in the next, with tapple's attachment operation in between). None
    means "not transmitted", not "zero permissions".
  - Script VM design (tapple 2026-11-22): `subtype` is the language
    (0=LSL, 1=Luau — the spec is correct). An LSL script may target any
    VM (lsl2/mono/luau — LSL on the Luau VM is legitimate); a Luau
    script targets luau only. LEGACY scripts (asset data predating the
    Luau-era format) carry no vm field at all: vm absent ⇔ legacy
    carry no vm field at all: vm absent ⇔ legacy
    (confirmed cross-viewer with the all-legacy "Dexter" test object,
    and the official "all 4 script types" test object shows explicit
    vm=lsl2/mono/luau for new LSL saves and vm=luau for Luau — absence
    is legacy, not elided-default).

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
    "ObjectPermissions",
    "Item",
    "Prim",
    "Object",
]


class ItemType(str, Enum):
    """Spec: type InventoryItemType = "script" | "notecard"."""

    SCRIPT = "script"
    NOTECARD = "notecard"


class ScriptLanguage(IntEnum):
    """Scripts only: the wire field `subtype` — the language: 0=LSL,
    1=Luau. An LSL script may carry vm lsl2/mono/luau (LSL on the Luau
    VM is legitimate); a Luau script carries vm=luau only; legacy
    scripts (pre-Luau data format) carry no vm at all."""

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
    """Spec ItemPermissions: owner and next_owner masks.

    The spec marks both required, but the viewer omits next_owner in
    practice (object/prim/item level, state-dependently — see module
    docstring). None means "not transmitted", not "zero permissions".
    """

    model_config = ConfigDict(extra="allow")
    owner: ItemPermFlags
    next_owner: ItemPermFlags | None = None


# The spec declares a separate ObjectPermissions interface with the
# identical two-mask shape; the PERM_* bits are the same constants for
# objects and items, so one model serves both.
ObjectPermissions = ItemPermissions


class Prim(BaseModel):
    """A linked (child) prim within a linkset (spec LinkedObject).

    Carries its own permissions mask and inventory. link_number is the
    SL link number (root=1, children >= 2). Observed (Alchemy linkset
    capture, 11 prims): link_description (usually "") and permissions
    are transmitted on every prim, so both are required; note that
    permissions.next_owner can be absent (see ItemPermissions). Avatar
    links appear as child prims (the owner's avatar while sitting on the
    object; with a worn complex attachment the attachment's items hang
    under the avatar link, which carries full perms).

    CAUTION (B14, 2026-11-30, both viewers): link_description is present
    but ALWAYS EMPTY at publication — object.publish answered "" for every
    child of a 133-prim and a 254-prim linkset, and object.list keeps doing
    so for minutes; the real values arrive later as a burst of one
    object.update per prim. So "" here means "not transmitted yet", NOT
    "this prim has no description": never baseline prim descriptions off a
    publish. See slsync NOTES.md B14.
    """

    model_config = ConfigDict(extra="allow")

    link_id: uuid.UUID
    link_number: int
    link_name: str
    link_description: str
    permissions: ObjectPermissions
    inventory: list[Item]


class Object(BaseModel):
    """Root of a linkset, as published by the viewer (spec PublishedObject).

    The fetch/invalidation unit for the engine: object.list returns full
    Objects and every read primitive addresses items inside them.
    object_description/region/owner_id/permissions/can_save_back are
    REQUIRED although the spec marks them optional — every object in
    evidence/*.log transmits all of them (same policy as Item; revise
    if a viewer is ever seen omitting one). owner_id is the NULL UUID
    on unowned (copyable) objects. linked_objects is observed ABSENT on
    a childless object and present on a linkset, so it stays optional.
    """

    model_config = ConfigDict(extra="allow")

    object_id: uuid.UUID
    object_name: str
    object_description: str
    region: str
    owner_id: uuid.UUID
    permissions: ObjectPermissions
    can_save_back: bool
    inventory: list[Item]
    linked_objects: list[Prim] | None = None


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
    subtype: ScriptLanguage | None = None  # scripts only: language (LSL=0, Luau=1)
    vm: ScriptVM | None = None  # scripts only; absent ⇔ legacy (pre-Luau data format)
    running: bool | None = None  # scripts only
    faulted: bool | None = None  # scripts only: runtime fault (crashed)
    permissions: ItemPermissions
    creator_id: uuid.UUID
    # Not in the spec: Alchemy 26.5.1 sends it on every item (asset
    # revision); official 26.5.0 does not — see module docstring.
    revision: int | None = None
