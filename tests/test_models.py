"""Unit + wire-drift tests for slsync.models.

The evidence tests validate every inventory item captured from live
viewers (evidence/*.log, "[HH:MM:SS.mmm in|out] <json>" framing)
against Item and pin the observed wire shape: a failure here means the
viewer transmitted something the spec/model doesn't cover (or stopped
transmitting something it used to).
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from slsync.models import (
    Item,
    ItemType,
    ItemPermFlags,
    ItemPermissions,
    Object,
    Prim,
    ScriptLanguage,
    ScriptVM,
)

EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence"
# Canonical --trace / tail --raw frame line (session.format_raw_frame):
# "[HH:MM:SS.mmm in ] <raw>" / "[HH:MM:SS.mmm out] <raw>" (direction
# left-padded to 3 chars). All evidence/*.log wire captures use this.
FRAME = re.compile(r"^\[\d\d:\d\d:\d\d\.\d\d\d (?:in |out)\] (.*)$")

def _captured_prims() -> list[dict]:
    prims: list[dict] = []
    for frame in _frames():

        def walk(o):
            if isinstance(o, dict):
                if {"link_id", "link_name", "inventory"} <= o.keys():
                    prims.append(o)
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(frame)
    return prims


# Drift pins. Invariant form, not exact-set: the captures span viewer
# versions whose field sets differ (see models.py "Observed viewer
# drift"): Alchemy 26.5.1 adds `revision` to every item, official 26.5.0
# has the plain 10-field spec set.
ITEM_CORE_FIELDS = frozenset(
    ("item_id", "name", "type", "description", "permissions", "creator_id")
)
ITEM_KNOWN_FIELDS = ITEM_CORE_FIELDS | frozenset(
    ("subtype", "vm", "running", "faulted", "revision")
)
OBJECT_REQUIRED_FIELDS = frozenset(
    (
        "object_id",
        "object_name",
        "object_description",
        "region",
        "owner_id",
        "permissions",
        "can_save_back",
    )
)
OBJECT_KNOWN_FIELDS = OBJECT_REQUIRED_FIELDS | frozenset(("inventory", "linked_objects"))
PRIM_REQUIRED_FIELDS = frozenset(
    ("link_id", "link_number", "link_name", "link_description", "permissions")
)
PRIM_KNOWN_FIELDS = PRIM_REQUIRED_FIELDS | frozenset(("inventory",))


def _frames():
    for path in sorted(EVIDENCE_DIR.glob("*.log")):
        for line in path.read_text().splitlines():
            m = FRAME.match(line.strip())
            if not m:
                continue
            try:
                yield json.loads(m.group(1))
            except json.JSONDecodeError:
                continue


def _captured_items() -> list[dict]:
    items: list[dict] = []
    for frame in _frames():

        def walk(o):
            if isinstance(o, dict):
                if {"item_id", "name", "type"} <= o.keys():
                    items.append(o)
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(frame)
    return items


def _captured_objects() -> list[dict]:
    objects: list[dict] = []
    for frame in _frames():

        def walk(o):
            if isinstance(o, dict):
                if {"object_id", "object_name", "inventory"} <= o.keys():
                    objects.append(o)
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(frame)
    return objects


# ---------------------------------------------------------------- evidence


def test_evidence_items_validate():
    items = _captured_items()
    assert items, "no inventory items found in evidence/*.log"
    for it in items:
        Item.model_validate(it)  # raises on drift


def test_evidence_pins_wire_shape():
    items = _captured_items()
    assert items
    for it in items:
        keys = frozenset(it)
        assert ITEM_CORE_FIELDS <= keys, f"missing core fields: {sorted(ITEM_CORE_FIELDS - keys)}"
        assert keys <= ITEM_KNOWN_FIELDS, f"unknown fields: {sorted(keys - ITEM_KNOWN_FIELDS)}"
        assert "owner" in it["permissions"]  # owner mask never omitted
    # Pinned viewer drift: Alchemy sends `revision` on every item, while
    # official 26.5.0 items carry the plain spec set (no revision):
    assert any("revision" in it for it in items)
    no_revision = [frozenset(it) for it in items if "revision" not in it]
    assert no_revision and all(s <= ITEM_KNOWN_FIELDS - {"revision"} for s in no_revision)


def test_evidence_objects_validate():
    objects = _captured_objects()
    assert objects, "no objects found in evidence/*.log"
    for o in objects:
        keys = frozenset(o)
        assert OBJECT_REQUIRED_FIELDS <= keys, f"missing: {sorted(OBJECT_REQUIRED_FIELDS - keys)}"
        assert keys <= OBJECT_KNOWN_FIELDS, f"unknown: {sorted(keys - OBJECT_KNOWN_FIELDS)}"
        obj = Object.model_validate(o)
        assert obj.inventory, "captured object has an empty inventory?"
        # wire-honest: None iff not transmitted
        assert (obj.linked_objects is None) == ("linked_objects" not in o)
    # The wiki PERM_ALL mask (0x7FFFFFFF) appears on at least one object
    # in the captures (boundary=KEEP retains it exactly):
    assert any(o["permissions"]["owner"] == 0x7FFFFFFF for o in objects)


def test_evidence_prims_validate():
    prims = _captured_prims()
    assert prims, "no linked prims found in evidence/*.log"
    for p in prims:
        keys = frozenset(p)
        assert PRIM_REQUIRED_FIELDS <= keys, f"missing: {sorted(PRIM_REQUIRED_FIELDS - keys)}"
        assert keys <= PRIM_KNOWN_FIELDS, f"unknown: {sorted(keys - PRIM_KNOWN_FIELDS)}"
        assert "owner" in p["permissions"]
    parsed = [Prim.model_validate(p) for p in prims]
    assert all(pr.inventory is not None for pr in parsed)
    assert all(pr.link_description is not None for pr in parsed)
    # Pinned drift: the viewer omits permissions.next_owner on at least
    # one prim (the owner's avatar link in the Alchemy capture):
    assert any(
        "permissions" in p and "next_owner" not in p["permissions"] for p in prims
    )


# ----------------------------------------------------------------- unit


def test_uuid_fields():
    it = Item.model_validate(
        {
            "item_id": "11111111-1111-1111-1111-111111111111",
            "name": "x",
            "type": "notecard",
            "description": "",
            "permissions": {"owner": 0, "next_owner": 0},
            "creator_id": "22222222-2222-2222-2222-222222222222",
        }
    )
    assert it.item_id == uuid.UUID("11111111-1111-1111-1111-111111111111")
    assert it.creator_id == uuid.UUID("22222222-2222-2222-2222-222222222222")
    # JSON dump is wire-shaped (hyphenated strings, ints):
    d = it.model_dump(mode="json")
    assert d["item_id"] == "11111111-1111-1111-1111-111111111111"
    assert d["creator_id"] == "22222222-2222-2222-2222-222222222222"


def test_bad_uuid_rejected():
    with pytest.raises(ValidationError):
        Item.model_validate({"item_id": "not-a-uuid", "name": "x", "type": "notecard"})


def test_enums():
    it = Item.model_validate(
        {
            "item_id": "33333333-3333-3333-3333-333333333333",
            "name": "s",
            "type": "script",
            "description": "",
            "subtype": 1,
            "vm": "luau",
            "running": True,
            "faulted": False,
            "permissions": {"owner": 0x4000, "next_owner": 0},
            "creator_id": "33333333-3333-3333-3333-333333333334",
        }
    )
    assert it.type is ItemType.SCRIPT
    assert it.type.value == "script"  # str-enum: carries the wire value
    assert it.subtype is ScriptLanguage.LUAU
    assert it.vm is ScriptVM.LUAU
    assert it.running is True
    assert it.faulted is False


def test_script_fields_absent_on_notecard():
    it = Item.model_validate(
        {
            "item_id": "44444444-4444-4444-4444-444444444444",
            "name": "n",
            "type": "notecard",
            "description": "",
            "permissions": {"owner": 0, "next_owner": 0},
            "creator_id": "44444444-4444-4444-4444-444444444445",
        }
    )
    assert it.subtype is None
    assert it.vm is None
    assert it.running is None
    assert it.faulted is None
    assert it.description == ""
    assert it.permissions.owner.value == 0


def test_unknown_enum_values_rejected():
    base = {
        "item_id": "55555555-5555-5555-5555-555555555555",
        "name": "s",
        "type": "script",
        "description": "",
        "permissions": {"owner": 0, "next_owner": 0},
        "creator_id": "55555555-5555-5555-5555-555555555556",
    }
    with pytest.raises(ValidationError):
        Item.model_validate({**base, "vm": "moon"})
    with pytest.raises(ValidationError):
        Item.model_validate({**base, "subtype": 2})
    with pytest.raises(ValidationError):
        Item.model_validate({"item_id": base["item_id"], "name": "l", "type": "landmark"})


def test_perm_flags():
    p = ItemPermissions.model_validate({"owner": 0x82000, "next_owner": 0})
    assert ItemPermFlags.MOVE in p.owner
    assert ItemPermFlags.TRANSFER in p.owner
    assert ItemPermFlags.COPY not in p.owner
    assert p.next_owner.value == 0
    assert p.model_dump(mode="json") == {"owner": 0x82000, "next_owner": 0}
    # observed on the wire: next_owner omitted (avatar link, Alchemy):
    only_owner = ItemPermissions.model_validate({"owner": 0x4000})
    assert only_owner.next_owner is None


def test_perm_flags_keep_unknown_bits():
    p = ItemPermissions.model_validate({"owner": 0x7FFFFFFF, "next_owner": 0x4000})
    assert p.owner.value == 0x7FFFFFFF  # raw mask retained exactly
    assert ItemPermFlags.MOVE in p.owner  # known bits still named/testable
    assert p.owner == ItemPermFlags(0x7FFFFFFF)
    # plain Flag: members do NOT compare equal to ints
    assert p.owner != 0x7FFFFFFF


def test_revision_field():
    base = {
        "item_id": "AAAA1111-2222-3333-4444-555566667777",
        "name": "x",
        "type": "notecard",
        "description": "",
        "permissions": {"owner": 0, "next_owner": 0},
        "creator_id": "AAAA1111-2222-3333-4444-555566667778",
    }
    assert Item.model_validate(base).revision is None  # official 26.5.0 shape
    with_rev = Item.model_validate({**base, "revision": 42})
    assert with_rev.revision == 42
    with pytest.raises(ValidationError):
        Item.model_validate({**base, "revision": "forty-two"})


def test_extra_fields_retained():
    it = Item.model_validate(
        {
            "item_id": "66666666-6666-6666-6666-666666666666",
            "name": "x",
            "type": "notecard",
            "description": "",
            "permissions": {"owner": 0, "next_owner": 0},
            "creator_id": "66666666-6666-6666-6666-666666666667",
            "some_future_field": 42,
        }
    )
    assert it.model_dump()["some_future_field"] == 42


def test_required_fields():
    full = {
        "item_id": "77777777-7777-7777-7777-777777777777",
        "name": "x",
        "type": "notecard",
        "description": "",
        "permissions": {"owner": 0, "next_owner": 0},
        "creator_id": "77777777-7777-7777-7777-777777777778",
    }
    for missing in ("item_id", "description", "permissions", "creator_id"):
        bad = {k: v for k, v in full.items() if k != missing}
        with pytest.raises(ValidationError):
            Item.model_validate(bad)


def test_prim_synthetic():
    # Real prims are pinned by test_evidence_prims_validate; this
    # exercises the field handling and the error path.
    full = {
        "link_id": "88888888-8888-8888-8888-888888888888",
        "link_number": 2,
        "link_name": "child",
        "link_description": "",
        "permissions": {"owner": 0xE000, "next_owner": 0},
        "inventory": [
            {
                "item_id": "88888888-8888-8888-8888-888888888889",
                "name": "s",
                "type": "script",
                "description": "",
                "subtype": 0,
                "vm": "lsl2",
                "running": True,
                "faulted": False,
                "permissions": {"owner": 0, "next_owner": 0},
                "creator_id": "88888888-8888-8888-8888-88888888888A",
            }
        ],
    }
    prim = Prim.model_validate(full)
    assert prim.link_number == 2
    assert prim.inventory[0].item_id == uuid.UUID("88888888-8888-8888-8888-888888888889")
    assert prim.permissions.owner.value == 0xE000
    # observed on every captured prim: link_description and permissions
    # are required (unlike the spec's optionality):
    bare = {k: v for k, v in full.items() if k not in ("link_description", "permissions")}
    with pytest.raises(ValidationError):
        Prim.model_validate(bare)
