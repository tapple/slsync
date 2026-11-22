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
    ItemType,
    Item,
    ItemPermFlags,
    ItemPermissions,
    ScriptLanguage,
    ScriptVM,
)

EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence"
FRAME = re.compile(r"^\[\d\d:\d\d:\d\d\.\d\d\d (?:in|out)\] (.*)$")

# What the captures actually show on every item (drift pin).
FULL_ITEM_FIELDS = frozenset(
    (
        "item_id",
        "name",
        "type",
        "description",
        "subtype",
        "vm",
        "running",
        "faulted",
        "permissions",
        "creator_id",
    )
)


def _captured_items() -> list[dict]:
    items: list[dict] = []
    for path in sorted(EVIDENCE_DIR.glob("*.log")):
        for line in path.read_text().splitlines():
            m = FRAME.match(line.strip())
            if not m:
                continue
            try:
                frame = json.loads(m.group(1))
            except json.JSONDecodeError:
                continue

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
        assert frozenset(it) == FULL_ITEM_FIELDS, f"wire shape drift: {sorted(it)}"
        assert set(it["permissions"]) == {"owner", "next_owner"}
    # Observed reality (the spec marks these optional; the viewer sends
    # them in every capture so far):
    assert all(it.get("creator_id") for it in items)
    # The viewer sends the wiki PERM_ALL mask (0x7FFFFFFF) in practice;
    # boundary=KEEP must retain it exactly:
    assert any(it["permissions"]["owner"] == 0x7FFFFFFF for it in items)
    full = next(it for it in items if it["permissions"]["owner"] == 0x7FFFFFFF)
    parsed = Item.model_validate(full)
    assert parsed.permissions.owner.value == 0x7FFFFFFF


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


def test_perm_flags_keep_unknown_bits():
    p = ItemPermissions.model_validate({"owner": 0x7FFFFFFF, "next_owner": 0x4000})
    assert p.owner.value == 0x7FFFFFFF  # raw mask retained exactly
    assert ItemPermFlags.MOVE in p.owner  # known bits still named/testable
    assert p.owner == ItemPermFlags(0x7FFFFFFF)
    # plain Flag: members do NOT compare equal to ints
    assert p.owner != 0x7FFFFFFF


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
