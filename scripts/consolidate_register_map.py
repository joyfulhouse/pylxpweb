#!/usr/bin/env python3
"""Merge the four register research PRs into docs/registers/register-map.yaml.

The inputs stay on their own branches and are read at pinned commits:

- #449 Codex map            docs/registers/codex/register-map.yaml
- #450 Opus map             docs/registers/register-map.json
- #452 Codex live data      docs/registers/live-codex/{holding,input,battery}.csv
- #454 Opus live data       docs/registers/live/observations.yaml
- #454 firmware analysis    docs/registers/live/FIRMWARE.md, entered by hand in ``FIRMWARE``

Grades are only kept or lowered, never raised; the rules are in ``grade_*``.
Hand decisions (names, conflicts, H20) live in ``OVERRIDES``.

The pinned commits must be in the clone:
``git fetch origin refs/pull/{449,450,452,454}/head``.

Usage: uv run python scripts/consolidate_register_map.py [--check]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from pylxpweb.registers.gridboss import GRIDBOSS_REGISTERS
from pylxpweb.registers.inverter_holding import INVERTER_HOLDING_REGISTERS
from pylxpweb.registers.inverter_input import INVERTER_INPUT_REGISTERS

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "registers"
PINS = {
    "449": "b042842def1b79f45f86edc3f07e5fc0ec668fc6",
    "450": "7bf104c3e03eea44efaaaf0b3ac7f433476b0efc",
    "452": "bad771df981b565ef5feaca78823cc6d2728e00e",
    "454": "f634bdfde672148efedb9ddfd77592e66db04430",
}
REPO = "https://github.com/joyfulhouse/pylxpweb"
GRADES = (
    "live-confirmed",
    "owner-reported",
    "cloud-correlated",
    "vendor-documented",
    "inferred",
)
LIVE = ("live-confirmed", "cloud-correlated")  # the grades our own readings can give
INVERTER = ("EG4_HYBRID", "EG4_OFFGRID", "LXP")
SPACES = {
    "inverter_holding": ("inverter", "holding", "H"),
    "inverter_input": ("inverter", "input", "I"),
    "gridboss_holding": ("gridboss", "holding", "GH"),
    "gridboss_input": ("gridboss", "input", "GI"),
}
# The protocol document that describes each family, by the id #450 gives it.
FAMILY_DOC = {
    "EG4_HYBRID": "eg4-18kpv-12lv-modbus",
    "EG4_OFFGRID": "6kxp-modbus-2023-10-28",
    "LXP": "luxpower-modbus-rtu-2024-04-26",
}
SCOPE = {
    "EG4_HYBRID": "18KPV fAAB-2727, FlexBOSS21 FAAB-2727",
    "GRIDBOSS": "GridBOSS IAAB-1600",
}
# GridBOSS holding registers whose portal name also exists on inverters but whose
# content identifies itself on the GridBOSS (serial, firmware, clock, device type).
SELF_EVIDENT = {2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 13, 14, 19}
# Names that only make sense on a GridBOSS, even where the portal also returns
# them for an inverter.
GRIDBOSS_NAME = re.compile(r"MIDBOX|MID_|SMART_LOAD_|SHEDDING_MODE|AC_COUPLE_EN_\d")
OBS_454 = "docs/registers/live/observations.yaml"


def show(pr: str, path: str) -> str:
    """A file of a source PR at its pinned commit."""
    return subprocess.run(
        ["git", "show", f"{PINS[pr]}:{path}"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def lowest(*grades: str) -> str:
    return max(grades, key=GRADES.index)


def snake(text: str) -> str:
    text = re.sub(r"^_?(?:12K_)?(?:MIDBOX_)?(?:HOLD|INPUT)_", "", text)
    text = re.sub(r"^HOLD_", "", text)
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return re.sub(r"^(func|bit)_(midbox_)?", "", text)


def scale_unit(text: str | None) -> tuple[float | None, str | None]:
    """Split a vendor unit such as ``0.1V`` into a multiplier and a unit."""
    if not text:
        return None, None
    match = re.fullmatch(r"\s*(0\.\d+|1(?=\D))?\s*(.*?)\s*", text)
    if not match:
        return None, text
    unit = (match[2] or "").replace("℃", "°C").replace("Kwh", "kWh")
    unit = {"Second": "s", "%A": "A", "1": "", "ASCII": "", "Writeonly": ""}.get(unit, unit)
    return float(match[1] or 1), unit or None


def raw_scale(text: str | None) -> float | None:
    """The multiplier in an #454 decode such as ``raw / 10``."""
    if text == "raw":
        return 1.0
    match = re.fullmatch(r"raw / (\d+)", text or "")
    return 1 / int(match[1]) if match else None


class Sources:
    """The four inputs, indexed by space and address."""

    def __init__(self) -> None:
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        live = yaml.load(show("454", OBS_454), loader)
        self.live: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
        self.weekly = []
        for row in live["observations"]:
            if isinstance(row["register"], int):
                self.live[row["space"], row["register"]].append(row)
            else:
                self.weekly.append(row)
        opus = json.loads(show("450", "docs/registers/register-map.json"))["registers"]
        for record in opus:  # #450 repeats #454's readings; they are read from #454 itself
            record["claims"] = [
                c for c in record["claims"] if not c["source"].startswith("live observation")
            ]
        self.opus = {(r["device"], r["space"], r["address"]): r for r in opus}
        codex = yaml.load(show("449", "docs/registers/codex/register-map.yaml"), loader)["maps"]
        self.codex = {
            (space, r["address"]): r["claims"] for space, m in codex.items() for r in m["records"]
        }
        self.windows = {space: m["windows"] for space, m in codex.items()}
        self.rr: dict[tuple[str, int], dict[str, dict[str, str]]] = defaultdict(dict)
        for name in ("holding", "input"):
            text = show("452", f"docs/registers/live-codex/{name}.csv")
            for row in csv.DictReader(io.StringIO(text)):
                kind = "gridboss" if row["device"] == "G" else "inverter"
                self.rr[f"{kind}_{name}", int(row["address"])][row["device"]] = row
        self.library: dict[tuple[str, int], list[Any]] = defaultdict(list)
        for space, table in (
            ("inverter_holding", INVERTER_HOLDING_REGISTERS),
            ("inverter_input", INVERTER_INPUT_REGISTERS),
            ("gridboss_input", GRIDBOSS_REGISTERS),
        ):
            for item in table:
                self.library[space, item.address].append(item)
        self.inverter_keys = {
            (address, claim["name"])
            for (device, space, address), record in self.opus.items()
            if device == "inverter" and space == "holding"
            for claim in record["claims"]
            if claim["source"] == "portal parameter read" and claim["name"]
        } | {
            (address, key)
            for (space, address), rows in self.live.items()
            if space == "inverter_holding"
            for row in rows
            for key in row.get("cloud_fields", [])
        }


# --------------------------------------------------------------------- grading


def nonzero(value: Any) -> bool:
    try:
        return float(value) != 0
    except (TypeError, ValueError):
        return bool(value)


def grade_live(row: dict[str, Any]) -> tuple[str, str | None]:
    """The grade #454 gave, lowered where its own data does not carry it.

    ``live-confirmed`` needs a nonzero decode checked a second way on the same
    family: a second nonzero value, or Home Assistant's own local read.
    """
    grade = row["confidence"]
    observed = row["observed"]
    if grade != "live-confirmed" or not row["space"].endswith("holding"):
        return grade, None
    if not isinstance(observed, dict) or not all(isinstance(v, dict) for v in observed.values()):
        return grade, None  # serial, firmware string and clock
    raws = {v.get("raw") for v in observed.values()}
    local = any(v.get("ha_local") for v in observed.values())
    if not any(nonzero(raw) for raw in raws):
        return "cloud-correlated", "raw 0 on every unit of this family"
    if len({r for r in raws if nonzero(r)}) < 2 and not local:
        return "cloud-correlated", "one value in this family and no local entity to check it"
    if any("minute" in str(f.get("decode")) for f in row.get("fields", [])) and max(raws) < 256:
        return "cloud-correlated", "minute byte was 0 in every reading"
    return grade, None


def shared_label(src: Sources, space: str, address: int, row: dict[str, Any]) -> bool:
    """A GridBOSS register whose portal names are all inverter names."""
    keys = row.get("cloud_fields") or []
    return (
        space == "gridboss_holding"
        and address not in SELF_EVIDENT
        and not any(GRIDBOSS_NAME.search(key) for key in keys)
        and bool(keys)
        and all((address, key) in src.inverter_keys for key in keys)
    )


# ------------------------------------------------------------------- per family


def vendor_rows(src: Sources, space: str, address: int, family: str) -> list[dict[str, Any]]:
    device, kind, _ = SPACES[space]
    record = src.opus.get((device, kind, address))
    doc = FAMILY_DOC.get(family)
    return [
        c
        for c in (record or {}).get("claims", [])
        if doc and family in c["families"] and c["source"].startswith(doc)
    ]


def opus_claims(src: Sources, space: str, address: int, family: str) -> list[dict[str, Any]]:
    device, kind, _ = SPACES[space]
    record = src.opus.get((device, kind, address))
    return [c for c in (record or {}).get("claims", []) if family in c["families"]]


def codex_claims(src: Sources, space: str, address: int, family: str) -> list[dict[str, Any]]:
    claims = src.codex.get((SPACES[space][2], address), [])
    return [c for c in claims if not c.get("models") or family in c["models"]]


def vendor_other(claims: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The Lux Power V23 row #449 indexed, if any."""
    return next((c for c in claims if c["grade"] == "vendor-documented"), None)


def part_name(text: str) -> str:
    """``hour`` or ``minute`` for one half of a packed time, else a plain name."""
    match = re.search(r"(?i)(hour|minute)_?\d*(_\d+)?$", text)
    return match[1].lower() if match else snake(text)


def bits_text(bits: Any) -> str:
    low, high = bits
    return str(low) if low == high else f"{low}-{high}"


def second_check(row: dict[str, Any], item: dict[str, Any]) -> bool:
    """Whether a field was seen to vary or was read locally as well.

    Being the only bit that fits one constant word is a single observation.
    """
    if item.get("ha_local"):
        return True
    readings = [v for v in row["observed"].values() if isinstance(v, dict)]
    if isinstance(item.get("observed"), dict):
        return len(set(item["observed"].values())) > 1
    if any(r.get("ha_local") for r in readings):
        return True  # whole-word and time fields: the local entity shows the same word
    return len({r.get("raw") for r in readings}) > 1


def fields_for(
    src: Sources, space: str, address: int, family: str, row: dict[str, Any] | None, cap: str
) -> list[dict[str, Any]]:
    """Packed fields, each with its own grade, keyed by bit range."""
    fields: dict[str, dict[str, Any]] = {}
    unplaced: list[dict[str, Any]] = []
    for item in (row or {}).get("fields", []):
        grade = item["confidence"]
        values = item.get("observed")
        decode = str(item.get("decode", ""))
        raws = [v.get("raw") for v in row["observed"].values()] if decode and row else []
        bits = item.get("bits")
        if bits is None and decode.startswith("low byte"):
            bits = "0-7"
        elif bits is None and decode.startswith("high byte"):
            bits = "8-15"
        if grade == "live-confirmed" and decode and bits and all(isinstance(r, int) for r in raws):
            part = [(r & 0xFF) if bits == "0-7" else r >> 8 for r in raws]
            if not any(part):
                grade = "cloud-correlated"
        if isinstance(values, dict) and grade == "live-confirmed" and not any(values.values()):
            grade = "cloud-correlated"
        if grade == "live-confirmed" and row and not second_check(row, item):
            grade = "cloud-correlated"
        key = item["cloud_field"]
        if (
            space == "gridboss_holding"
            and address not in SELF_EVIDENT
            and (address, key) in src.inverter_keys
            and not GRIDBOSS_NAME.search(key)
        ):
            grade = "inferred"  # an inverter's label; nothing ties it to a GridBOSS
        entry: dict[str, Any] = {"bits": bits} if bits else {}
        entry["name"] = part_name(item["cloud_field"])
        entry["portal_key"] = item["cloud_field"]
        if decode and "byte" not in decode:
            entry["decode"] = decode
        entry["grade"] = lowest(grade, cap)
        if bits:
            fields[bits] = entry
        else:
            unplaced.append(entry)
    for claim in vendor_rows(src, space, address, family):
        if "bits" not in claim:
            continue
        bits = bits_text(claim["bits"])
        name = re.sub(r"^b\d+(-\d+)? ", "", claim["name"])
        if bits in fields:
            fields[bits].setdefault("vendor_name", name)
            continue
        if re.fullmatch(r"(?i)rsvd?\d*|reserved.*|all", name.split(".")[-1]):
            continue
        entry = {"bits": bits, "name": part_name(name.split(".")[-1]), "vendor_name": name}
        scale, unit = scale_unit(claim.get("unit"))
        if scale not in (None, 1.0):
            entry["scale"] = scale
        if unit:
            entry["unit"] = unit
        entry["grade"] = "vendor-documented"
        if overlaps(bits, fields):
            entry["conflict"] = "overlaps a field with stronger evidence"
        fields[bits] = entry
    for item in src.library.get((space, address), []):
        position = getattr(item, "bit_position", None)
        if position is None or family not in getattr(item, "models", ()):
            continue
        bits = bits_text((position, position + item.field_width - 1))
        if bits in fields:
            fields[bits]["library_name"] = item.canonical_name
            if "portal_key" not in fields[bits]:
                fields[bits]["name"] = item.canonical_name
        elif not overlaps(bits, fields):
            fields[bits] = {
                "bits": bits,
                "name": item.canonical_name,
                "library_name": item.canonical_name,
                "grade": "inferred",
            }
    return sorted(fields.values(), key=lambda f: int(f["bits"].split("-")[0])) + unplaced


def overlaps(bits: str, fields: dict[str, Any]) -> bool:
    def span(text: str) -> set[int]:
        low, _, high = text.partition("-")
        return set(range(int(low), int(high or low) + 1))

    return any(span(bits) & span(other) for other in fields)


def build(src: Sources, space: str, address: int, family: str) -> dict[str, Any] | None:
    """One family's entry for one register, or None when nothing names it."""
    library = [
        d
        for d in src.library.get((space, address), [])
        if family == "GRIDBOSS" or family in getattr(d, "models", ())
    ]
    whole = next((d for d in library if getattr(d, "bit_position", None) is None), None)
    vendors = vendor_rows(src, space, address, family)
    opus = opus_claims(src, space, address, family)
    codex = codex_claims(src, space, address, family)
    rows = src.live.get((space, address), []) if family in SCOPE else []
    row = rows[0] if rows else None
    shared = False
    other = vendor_other(codex)
    entry: dict[str, Any] = {"space": space, "address": address, "families": [family]}
    notes: list[str] = []
    conflicts: list[str] = []
    sources: list[str] = []

    # Grade and basis.
    if row:
        grade, why = grade_live(row)
        basis = row["basis"]
        shared = shared_label(src, space, address, row)
        if why:
            basis = basis.split("; ")[0].rstrip(".") + "."
        if why and not shared:
            conflicts.append(f"#454 says live-confirmed; lowered here: {why}.")
        if shared and grade != "inferred":
            conflicts.append(
                f"#454 says {row['confidence']}; lowered here: the portal gives this address the "
                "inverter's label and nothing shows that it applies to a GridBOSS."
            )
            grade = "inferred"
        if grade == "vendor-documented" and not vendors:
            grade = "inferred"
            basis = "Listed in the Lux Power table only, not in the EG4 18KPV-12LV table."
            conflicts.append("#454 says vendor-documented; lowered here: other family's table.")
        sources.append(f"454 {row['confidence']}")
    elif vendors:
        grade, basis = "vendor-documented", "The protocol table for this family lists it."
    elif any(c["name"] and c["source"] == "portal parameter read" for c in opus):
        grade, basis = "inferred", "Portal label on a dump of this family; no raw word was seen."
    elif other and family == "LXP":
        grade, basis = "vendor-documented", LATER_TABLE
    elif other:
        grade, basis = "inferred", "Listed in the Lux Power table only."
    elif library:
        grade, basis = "inferred", "Library definition only."
    elif any(c["name"] and c["grade"] != "unknown" for c in opus):
        grade, basis = "inferred", "Notes in the eg4_web_monitor register keeper only."
    else:
        return None
    for device, rr in sorted(src.rr.get((space, address), {}).items()):
        if family in SCOPE and (rr["cloud_fields" if "holding" in space else "cloud_field"]):
            sources.append(f"452 {device} {rr['grade']}")

    # Name.
    portal = list(row.get("cloud_fields", [])) if row else []
    if not portal and "holding" in space:
        portal = [c["name"] for c in opus if c["source"] == "portal parameter read" and c["name"]]
    portal = [k for k in dict.fromkeys(portal) if "LSP" not in k or space == "gridboss_holding"]
    peer = next(iter(src.live.get((space, address), [])), None)  # another family's live row
    if whole:
        name = whole.canonical_name
    elif not row and peer and len(vendors) > 2 and not peer["name"].startswith("b0-"):
        name = snake(peer["name"])
    elif row and not row["name"].startswith("b0-"):
        name = snake(row["name"])
    elif portal:
        name = snake(portal[0])
    elif vendors:
        name = snake(re.sub(r"^b\d+(-\d+)? ", "", vendors[0]["name"]).split(".")[0])
    elif other:
        name = snake(other["name"])
    elif library:
        name = f"packed_word_{address}"
    else:
        label = row["name"] if row else next(c["name"] for c in opus if c["name"])
        name = snake(re.sub(r"^b\d+(-\d+)? ", "", label).split(";")[0].split(".")[-1])[:60]
    entry["name"] = name
    words = next(
        (
            n
            for n in (
                row and row.get("words"),
                2 if whole is not None and whole.bit_width == 32 else None,
            )
            if n and n > 1
        ),
        None,
    )
    if words:
        entry["words"] = words

    # Encoding.
    plain = next((v for v in vendors if "bits" not in v), None)
    v_scale, v_unit = scale_unit(plain.get("unit") if plain else None)
    if v_unit and "/" in v_unit:  # a unit that depends on another register
        v_scale = v_unit = None
    l_scale = 1 / whole.scale.value if whole is not None else None
    if row and (grade in LIVE or not (plain and plain.get("unit"))):
        text = row.get("encoding") or row.get("scale")
        scale = raw_scale(text)
        if scale is None and text:
            entry["encoding"] = text
        unit = row.get("unit")
    elif plain and plain.get("unit"):
        scale, unit = v_scale, v_unit
    elif other and other.get("scale") is not None:
        scale, unit = other["scale"], other.get("unit")
    elif whole is not None:
        scale, unit = l_scale, whole.unit or None
    else:
        scale, unit = None, None
    if plain and "/" in (plain.get("unit") or "") and not (row and grade in LIVE):
        scale = unit = None
        entry["encoding"] = f"unit per the vendor table: {plain['unit']}"
    if scale is not None:
        entry["scale"] = scale
    if unit:
        entry["unit"] = unit
    signed = whole is not None and whole.signed
    if signed:
        entry["signed"] = True
    if plain and plain.get("range"):
        # Some #450 cells carry the page number that followed them in the PDF ("8/41").
        text = re.sub(r"\d/41$", "", plain["range"])
        if re.match(r"[-\d'\[(]", text):  # the rest is description text
            entry["vendor_range"] = text
    if plain and row and scale is not None and v_scale is not None and plain.get("unit"):
        same = abs(v_scale - scale) < 1e-9 and (v_unit or "").lower() == (unit or "").lower()
        if not same and v_unit and unit and grade in LIVE:
            conflicts.append(
                f"Vendor table says {plain['unit']}; the live reads fit {scale:g} {unit}."
            )
    fields = fields_for(src, space, address, family, row, "inferred" if shared else GRADES[0])
    if row and not row.get("fields") and "byte" in str(row.get("encoding")):
        for field in fields:  # the live decode covers both bytes
            field["grade"] = grade
    if fields:
        entry["fields"] = fields
        if not unit:
            entry.pop("scale", None)

    # Access.
    if space.endswith("input") or whole is not None and not whole.writable:
        entry["access"] = "R"
    elif vendors or any(c.get("access") == "RW-class" for c in codex) or library:
        entry["access"] = "RW-documented"
    else:
        entry["access"] = "unverified"

    entry["grade"] = grade
    entry["basis"] = basis
    if family in SCOPE and row:
        entry["scope"] = SCOPE[family]
    if vendors:
        entry["vendor_name"] = "; ".join(dict.fromkeys(v["name"] for v in vendors))
    if portal:
        entry["portal_keys"] = portal
    if whole is not None:
        entry["library_name"] = whole.canonical_name
    if row and row.get("note"):
        notes.append(row["note"])
    for claim in (c for c in opus if c.get("keeper_grade") == "portal-correlated"):
        if not row:
            notes.append(f"Keeper, portal-correlated ({claim['scope']}): {claim['name']}.")
    traces = [c for c in opus if c["grade"] == "firmware-confirmed"]
    for claim in traces:
        notes.append(f"Firmware trace ({claim['scope']}): {claim['name']}.")
    for claim in (c for c in opus if c["grade"] == "live-observed"):
        where = f"bits {bits_text(claim['bits'])}: " if "bits" in claim else ""
        scope = re.sub(r" \(SYNTH\d+\)", "", claim["scope"])
        notes.append(f"Recorded setting change ({scope}): {where}{claim['name']}.")
    if notes:
        entry["notes"] = notes
    if conflicts:
        entry["conflicts"] = conflicts
    if opus:
        labels = dict.fromkeys(
            c["source"].replace("llmwiki register keeper ", "keeper ")
            for c in opus
            if c["source"] != "pylxpweb register definition"
        )
        sources.append(f"450 {', '.join(labels)}" if labels else "450 library")
    keys = dict.fromkeys(c["source"] for c in codex if c["source"] != "RR")
    if keys:
        sources.append(f"449 {', '.join(keys)}")
    entry["sources"] = sources
    return entry


# ------------------------------------------------------------- hand decisions

ALL_INV = INVERTER
LATER_TABLE = (
    "Listed in the newer Lux Power table (#449, key L, revision V23). Many of its rows were added "
    "in 2024-2025, so older firmware may not have them."
)
H20_NOTE = (
    "The FAAB-27, CEAA-05 and CCAA-xx15 images store one byte and always return a zero high byte. "
    "UNRESOLVED on other firmware: on one LXP-LB-BR site (EAAB-2A2B) the low byte is the mode and "
    "the high byte stays 0x02 (#798); on EAAB-2728 the same units read 0 (#603). "
    "What a value means depends on the model: see enumerations."
)
XP = "the CEAA-05 (12000XP) and CCAA-xx15 (6000XP) images"
NO_WRITER = f"There is no write handler in {XP} (firmware-confirmed, #454 FIRMWARE)"
LAYOUT = "that the image fills this word from other data; not what it means"
FLAT = "The library names this word {lib}; the portal, HA and both maps show a packed time."
OVERRIDES: list[dict[str, Any]] = [
    {
        "at": ("inverter_holding", [20], ["EG4_HYBRID"]),
        "set": {
            "status": "unresolved",
            "access": "refused",
            "grade_covers": "the name and storing 0-7 with a zero high byte on an 18KPV; not what "
            "a mode does",
            "observed_values": {0: "NO PV", 4: "PV1 & PV2"},
        },
        "conflicts": [H20_NOTE],
    },
    {
        "at": ("inverter_holding", [20], ["LXP"]),
        "set": {
            "status": "unresolved",
            "access": "refused",
            "grade_covers": "the name and the documented enumerations; not the high byte",
        },
        "conflicts": [H20_NOTE],
    },
    {
        "at": ("inverter_holding", [20], ["EG4_OFFGRID"]),
        "set": {
            "status": "unresolved",
            "access": "refused",
            "encoding": "one byte; the high byte always reads 0",
            "grade_covers": "the name, the storage and the accepted values 0-4; not what a mode "
            "does to the PV inputs",
        },
        "notes": [
            f"Firmware: {XP} accept 0-4, refuse 5 and above, and default to 4. A settings check "
            "keeps 0, 3 and 4 and turns 1 and 2 into 4 (firmware-confirmed); it probably runs at "
            "start-up (firmware-suggested).",
            "Firmware: the 12000XP menu names are under enumerations (firmware-confirmed). The "
            "6000XP image has no menu text, so the names are only suggested there.",
        ],
        "conflicts": [
            'The hybrid names do not fit: the 12000XP menu calls 0 "DC source input", not no PV, '
            'and 3 "Same for 2 MPPTs", not PV3.',
            H20_NOTE,
        ],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_holding", [234], ["EG4_HYBRID"]),
        "notes": [
            "Live write test on a FlexBOSS21 (2026-07-12): holding 233 bit 0 and this word in one "
            "frame started a quick charge of the requested 5 minutes, and an early stop set this "
            "word to 0 (#229).",
            "On an 18KPV this word counted down 7, 6, 5 while a portal quick charge ran and "
            "holding 233 bit 0 was set (eg4 #251).",
            "Neither record includes the register dumps, so the grade stays.",
        ],
        "sources": ["pylxpweb #229", "eg4 #251"],
    },
    {
        "at": ("inverter_holding", [234], ["LXP"]),
        "notes": [
            "An owner's LXP-LB shows 60 here when quick charge starts and takes a higher value to "
            "extend it. It refuses a write while quick charge is off."
        ],
        "sources": ["eg4 #251"],
    },
    {
        "at": ("inverter_holding", [11], ["EG4_OFFGRID"]),
        "conflicts": [
            "The tables put the inverter reboot at different bits: bit 5 in the 6000XP table, bit "
            "7 in the 18KPV and Lux Power tables. Bit 5 is a BMS charge switch in the 18KPV table. "
            "Not tested, so never offer a reboot bit."
        ],
    },
    {
        "at": ("inverter_holding", [136, 193], ["EG4_OFFGRID", "LXP"]),
        "conflicts": [
            "The hybrid portal decodes this as 1 / raw; the table says %Pm/Hz. Not tested on this "
            "family."
        ],
    },
    {
        "at": ("inverter_holding", [16, 22], ["EG4_OFFGRID"]),
        "conflicts": [f"{NO_WRITER}. It can still be read."],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_holding", [67, 115, 116, 117, 118, 134, 135, 136], ["EG4_OFFGRID"]),
        "conflicts": [f"{NO_WRITER}."],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_holding", [15, 64, 65], ["EG4_OFFGRID"]),
        "notes": [f"Firmware: same address in {XP} (firmware-confirmed)."],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_holding", [*range(68, 74)], ["EG4_OFFGRID"]),
        "notes": [
            f"Firmware: same address in {XP}, hour in the low byte and minute in the high byte "
            "(firmware-confirmed)."
        ],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_holding", [158], ["EG4_OFFGRID"]),
        "notes": ["Firmware: the XP images accept 384-570, FAAB-27 accepts 400-570."],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_input", [3], ["EG4_OFFGRID"]),
        "notes": ["Firmware: a constant 0 in the CEAA-05 image (firmware-suggested)."],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_input", [171, 172], ["EG4_OFFGRID"]),
        "conflicts": [
            "Not in the ceaa-0709 image. A 12000XP reads 0 here while the portal shows 5259.4 kWh "
            "of total usage (eg4 #659)."
        ],
    },
    {
        "at": ("gridboss_holding", [20], ["GRIDBOSS"]),
        "notes": [
            "Firmware: the IAAB-16 image stores this as the smart port modes, two bits per port, "
            "and accepts 0-255 (firmware-confirmed)."
        ],
        "sources": ["454 FIRMWARE Other families"],
    },
    {
        "at": ("inverter_holding", [26], ALL_INV),
        "drop_fields": True,
        "set": {"name": "grid_connect_voltage_high"},
        "conflicts": [
            "The library defines ten LSP schedule bits here. The portal returns those names as an "
            "overlay; the word itself reads 2520 for 252 V on an 18KPV."
        ],
    },
    *(
        {
            "at": ("inverter_holding", [address], ALL_INV),
            "set": {"name": name},
            "conflicts": [f"The library calls this {library}. {why}"],
        }
        for address, name, library, why in (
            (59, "reactive_power_command_type", "reactive_power_mode (0-4)", "Vendor range: 0-7."),
            (
                60,
                "active_power_percent_command",
                "reactive_power_pv_mode (0-4)",
                "Both hybrids read 100 under an active-power percent name.",
            ),
            (
                61,
                "reactive_power_percent_command",
                "reactive_power_setting (-100 to 100, signed)",
                "The vendor row is an unsigned percent.",
            ),
            (
                62,
                "power_factor_command",
                "reactive_power_pv_setting (-100 to 100 %)",
                "Both hybrids read 1000, a power factor of 1.",
            ),
            (
                90,
                "eps_voltage_setting",
                "output_voltage_select (index 0-3)",
                "Both hybrids read 240, a voltage.",
            ),
            (
                91,
                "eps_frequency_setting",
                "output_frequency_select (index 0-1)",
                "Both hybrids read 60, a frequency.",
            ),
        )
    ),
    *(
        {"at": (space, [address], (*ALL_INV, "GRIDBOSS")), "set": {"name": name}}
        for space in ("inverter_holding", "gridboss_holding")
        for address, name in (
            (12, "clock_year_month"),
            (13, "clock_day_hour"),
            (14, "clock_minute_second"),
        )
    ),
    *(
        {
            "at": ("inverter_holding", [address], ALL_INV),
            "set": {"name": f"ac_charge_window_{(address - 68) // 2 + 1}_{edge}"},
            "conflicts": [FLAT.format(lib=library)],
        }
        for address, edge, library in (
            (68, "start", "ac_charge_start_hour_1"),
            (69, "end", "ac_charge_start_minute_1"),
            (70, "start", "ac_charge_end_hour_1"),
            (71, "end", "ac_charge_end_minute_1"),
            (72, "start", "ac_charge_enable_period_1"),
            (73, "end", "ac_charge_enable_period_2"),
        )
    ),
    {
        "at": ("inverter_holding", [69], ["EG4_OFFGRID", "LXP"]),
        "remove": ["scale", "unit", "vendor_range"],
        "fields": {
            "0-7": {"name": "hour", "grade": "vendor-documented"},
            "8-15": {"name": "minute", "grade": "vendor-documented"},
        },
    },
    {
        "at": ("inverter_holding", [226], ["EG4_HYBRID"]),
        "fields": {"10": {"name": "midbox_en"}},
    },
    {
        "at": ("inverter_holding", [101, 102], ["EG4_HYBRID"]),
        "conflicts": ["Vendor range and library maximum are 140 A; both hybrids read 250."],
    },
    {
        "at": ("inverter_holding", [112], ALL_INV),
        "conflicts": [
            "The portal calls this HOLD_SET_MASTER_OR_SLAVE, a parallel role rather than a type."
        ],
    },
    {
        "at": ("inverter_holding", [103], ["LXP"]),
        "conflicts": [
            "An LXP-LB showed 12.1 kW for raw 121 (eg4_web_monitor #274), which is not a percent."
        ],
    },
    {
        "at": ("inverter_holding", [176], ["EG4_HYBRID"]),
        "conflicts": ["The only value seen is 65535, which may mean no limit."],
    },
    {
        "at": ("inverter_holding", [110], ["EG4_HYBRID"]),
        "fields": {
            "10": {"name": "take_load_together", "grade": "live-confirmed"},
            "14": {"name": "green_en", "grade": "live-confirmed"},
        },
    },
    {
        "at": ("inverter_holding", [179], ["EG4_HYBRID"]),
        "fields": {
            "3": {"name": "pv_sell_to_grid_en", "grade": "live-confirmed"},
            "15": {"name": "on_grid_always_on", "grade": "live-confirmed"},
        },
        "conflicts": [
            "Bit 3 is battery_wakeup_enable in the library and vendor row; recorded toggles on "
            "both hybrids moved it with FUNC_PV_SELL_TO_GRID_EN."
        ],
    },
    {
        "at": ("inverter_holding", [158, 159, 160], ["EG4_HYBRID"]),
        "set": {
            "grade": "live-confirmed",
            "basis": "Portal and raw word agree, and a recorded setting change was stored and "
            "restored on an 18KPV and a FlexBOSS21.",
        },
    },
    {
        "at": ("inverter_holding", [110, 158, 159, 160, 179, 202, 227], ["EG4_HYBRID"]),
        "set": {"access": "RW-recorded"},
    },
    {
        "at": ("inverter_holding", [158, 159, 160, 161], ["EG4_OFFGRID"]),
        "set": {"access": "RW-traced"},
    },
    {
        "at": ("inverter_holding", [233], ["EG4_OFFGRID"]),
        "set": {"access": "unverified"},
        "conflicts": [
            "Firmware traces: the CEAA image rejects this register, and the CCAA image passes only "
            "bits 1 and 2 to the DSP."
        ],
    },
    {
        "at": ("inverter_holding", [601, 603, 606], ["EG4_HYBRID"]),
        "set": {"status": "unresolved"},
        "conflicts": [
            "Two meanings: the portal's setting, and a word of the weekly forced-charge block "
            "(H556-H611), which is how the FAAB-27 firmware uses it. Both units read 0."
        ],
    },
    {
        "at": ("inverter_input", [13, 14, 21, 22], ["EG4_HYBRID"]),
        "set": {"name": "dsp_word_meaning_unknown", "status": "unresolved"},
        "remove": ["scale", "unit"],
    },
    {
        "at": ("inverter_holding", [21], ["EG4_OFFGRID"]),
        "conflicts": [
            "Bit 7 is stored but unused on the CEAA and CCAA images: it does not gate AC charging "
            "there, as it does on hybrids."
        ],
    },
    {
        "at": ("inverter_holding", [22], ["EG4_OFFGRID"]),
        "conflicts": [
            "A 12000XP reads raw 65 and a 12000XP portal dump shows 6.5 V. That agrees on the "
            "scale but is far below the documented 90-500 V. An SNA PRO-EU has 80 V (eg4 #760)."
        ],
    },
    {
        "at": ("inverter_holding", [66], ["EG4_OFFGRID"]),
        "conflicts": [
            "Not 0.1 kW steps here: an SNA PRO-EU reads raw 100 and its portal shows 100 (eg4 "
            "#760), and a 12000XP also reads raw 100. The CEAA and CCAA images refuse more than "
            "100. Percent fits, but no measured charge power confirms it."
        ],
    },
    {
        "at": ("inverter_holding", [176], ["EG4_OFFGRID"]),
        "conflicts": [
            "Models differ: an SNA PRO-EU reads raw 90 and its portal shows 9, so 0.1 kW (eg4 "
            "#760). On 12000XPs, raw 240 and a portal value of 24 (#289) fit that, but a "
            "portal shows 2400 for a unit with older firmware (ceaa-0507)."
        ],
    },
    {
        "at": ("inverter_holding", [177], ["EG4_OFFGRID"]),
        "conflicts": [
            "Watts are right here: an SNA PRO-EU reads raw 7370 and its portal shows 7370 (eg4 "
            "#760), a 12000XP reads raw 15000, and two 12000XP portals show 5000 "
            "(docs/inverters) and 10000 (#289)."
        ],
    },
    {
        "at": ("inverter_holding", [115, 134], ["EG4_OFFGRID"]),
        "conflicts": [
            "0.01 Hz is right on an SNA PRO-EU: at 50 Hz it reads raw 5020 and 4980 (eg4 #760). "
            "12000XP units read 0."
        ],
    },
    {
        "at": ("inverter_holding", [115, 134], ["LXP"]),
        "conflicts": [
            "0.001 Hz, not the 0.01 Hz of the table, on an LXP-EU 12K and an LXP-LB 10K: raw 50250 "
            "and 49960, portal 50.25 and 49.96; raw 60240 and 59760, portal 60.24 and 59.76 (eg4 "
            "#668, #603, docs/inverters)."
        ],
    },
    {
        "at": ("inverter_holding", [66], ["LXP"]),
        "conflicts": [
            "Not settled: two LXP-EU 12K portals show 5.5, which fits 0.1 kW (docs/inverters), but "
            "an LXP 3.6K reads 100, which fits percent (#767)."
        ],
    },
    {
        "at": ("inverter_holding", [82], ["LXP"]),
        "conflicts": [
            "Not settled: an LXP-LB 10K shows 10 and later reads raw 100 (#603), but settings had "
            "changed in between. An LXP 3.6K reads 100, which fits percent (#767)."
        ],
    },
    {
        "at": ("inverter_holding", [74], ["LXP"]),
        "conflicts": [
            "0.1 kW, not the percent of the table, on an LXP-EU 12K: raw 120 (eg4 #668), portal 12 "
            "(docs/inverters). An LXP 3.6K reads 100, which fits percent (#767)."
        ],
    },
    {
        "at": ("inverter_holding", [176, 177], ["LXP"]),
        "conflicts": [
            "0.1 kW, not the watts of the table, on an LXP-EU 12K: raw 65535 and 120, portal "
            "6553.5 and 12 (eg4 #668, docs/inverters). An LXP-LB 10K fits too (#603)."
        ],
    },
    {
        "at": ("inverter_holding", [67], ["EG4_OFFGRID"]),
        "conflicts": [
            "Not the active stop on the CEAA and CCAA images, which use holding 161. It reads 0 on "
            "12000XP units and the same as holding 161 on an SNA PRO-EU (eg4 #760)."
        ],
    },
    {
        "at": ("inverter_input", [81, 82, 98], ["EG4_OFFGRID"]),
        "conflicts": [
            "0.1 A fits a 12000XP, not the 0.01 A in the table: limits of 140 A, and 17.1 A at "
            "52.8 V for 903 W (eg4 #659)."
        ],
    },
    {
        "at": ("inverter_input", [14], ["EG4_OFFGRID"]),
        "conflicts": [
            "A 12000XP read 2355.3 V here in two captures about 65 days apart, so it is not a "
            "voltage on that unit."
        ],
    },
    {
        "at": ("inverter_input", [193], ["EG4_OFFGRID"]),
        "conflicts": [
            "The 6000XP table calls this the T-phase power factor. A 12000XP reads 120.0 V here, "
            "and with input 194 the two legs add up to input 12."
        ],
    },
    {"at": ("inverter_input", [125], ["EG4_OFFGRID"]), "set": {"words": 2}},
    {
        "at": ("inverter_input", [21, 22, 123, 124, 125], ["EG4_OFFGRID"]),
        "conflicts": [
            "A 12000XP firmware image uses this word for something else; see the entry with models."
        ],
    },
    {
        "at": ("inverter_input", [188, 189], ["EG4_OFFGRID"]),
        "conflicts": ["The decoded 12000XP image does not implement this register."],
    },
    {
        "at": ("inverter_input", [176, 177, 178], ["LXP"]),
        "set": {"models": ["three-phase models"]},
    },
    {
        "at": ("inverter_input", [208, 209], ["LXP"]),
        "set": {"models": ["TriP 6-20k"]},
    },
    {
        "at": ("inverter_input", [*range(176, 192), 206, 207, 208, 209], ALL_INV),
        "notes": ["The Lux Power table describes this for three-phase models."],
    },
    {"at": ("inverter_holding", [2], ["EG4_OFFGRID", "LXP"]), "set": {"words": 5}},
    {
        "at": ("inverter_input", [19], ALL_INV),
        "set": {
            "encoding": "x / 1000 for 0 < x <= 1000; (1000 - x) / 1000 for 1000 < x < 2000; "
            "0 and 2000 are not defined"
        },
        "remove": ["scale"],
        "notes": ["Only 1.0 was seen live, so the second branch rests on the vendor table."],
    },
    {
        "at": ("inverter_input", [5], ["EG4_HYBRID"]),
        "fields": {"0-7": {"grade": "live-confirmed"}},
    },
    *(
        {
            "at": ("inverter_input", [address], ALL_INV),
            "set": {"name": name},
            "conflicts": [
                f"The library calls this {library}, 0.01 A. The vendor tables list the grid "
                "auto-test here, and no live read tells them apart."
            ],
        }
        for address, name, library in (
            (72, "auto_test_limit", "pv1_current"),
            (73, "auto_test_default_time", "pv2_current"),
            (74, "auto_test_trip_value", "pv3_current"),
            (75, "auto_test_trip_time", "battery_current_inv"),
        )
    ),
    {
        "at": ("inverter_holding", [161], ["EG4_OFFGRID"]),
        "set": {
            "grade": "vendor-documented",
            "basis": "Static trace of the CEAA and CCAA images (writer check and consumer).",
        },
    },
    {
        "at": ("gridboss_holding", [318, 321], ["GRIDBOSS"]),
        "set": {"name": "unnamed", "status": "unresolved"},
    },
    {
        "at": ("inverter_input", [131, 132], ["EG4_OFFGRID"]),
        "set": {"unit": "VA"},
    },
    {
        "at": ("inverter_input", [131], ["EG4_HYBRID"]),
        "set": {
            "name": "directional_dsp_power",
            "status": "unresolved",
            "basis": "Static trace of the FAAB-2727 image; the physical meaning is open.",
        },
        "remove": ["scale", "unit"],
        "conflicts": ["Vendor table and library call this L1 apparent power; the trace differs."],
    },
    {
        "at": ("inverter_input", [132], ["EG4_HYBRID"]),
        "set": {
            "name": "persistent_event_counter",
            "status": "unresolved",
            "basis": "Static trace of the FAAB-2727 image; the physical meaning is open.",
        },
        "remove": ["unit"],
        "conflicts": ["Vendor table and library call this L2 apparent power; the trace differs."],
    },
    {
        "at": ("gridboss_holding", [20], ["GRIDBOSS"]),
        "fields": {"0-1": {"grade": "live-confirmed"}, "6-7": {"grade": "live-confirmed"}},
    },
    {
        "at": ("gridboss_holding", [229], ["GRIDBOSS"]),
        "fields": {
            "8": {"grade": "live-confirmed"},
            "13": {"name": "smart_port_2_shedding_en", "grade": "live-confirmed"},
        },
    },
    {
        "at": ("gridboss_holding", [2101], ["GRIDBOSS"]),
        "fields": {
            "2": {"name": "smart_load_base_on_2", "grade": "live-confirmed"},
            "3": {"name": "smart_load_base_on_3", "grade": "live-confirmed"},
            "4": {"name": "smart_load_base_on_4", "grade": "live-confirmed"},
        },
    },
    {
        "at": ("gridboss_holding", [225], ["GRIDBOSS"]),
        "conflicts": ["Hazard: a write here can start a generator. Diagnostic use only."],
    },
    {
        "at": ("gridboss_holding", [227], ["GRIDBOSS"]),
        "conflicts": ["Reads 120 on both cloud paths; the time unit is not known."],
    },
]


def traced(addresses: list[int], grade: str, text: str, **change: Any) -> dict[str, Any]:
    """A FIRMWARE.md finding. It covers one FAAB-27 image and raises no grade by itself."""
    return {
        "at": ("inverter_holding", addresses, ["EG4_HYBRID"]),
        "notes": [f"Firmware ({IMAGE}), {grade}: {text}"],
        "sources": ["454 FIRMWARE"],
        **change,
    }


IMAGE = "one FAAB-27 image, static"
FIRMWARE: list[dict[str, Any]] = [
    traced(
        [19],
        "confirmed",
        "read-back is (machine << 13) | (odm << 9) | low byte, with 4 ODM bits and 2 machine "
        "bits; bit 15 is not placed. The write uses another layout and an extra check.",
        fields={"13-14": {"name": "machine_type", "grade": "cloud-correlated"}},
        drop_bits=["13-15"],
        set={"grade_covers": "fields; the whole word and its use as a model code are confirmed"},
    ),
    traced(
        [20],
        "confirmed",
        "a write of 8 or more, taken as the full 16 bits, is refused; the value is stored as one "
        "byte and always reads back with a zero high byte. 0-7 are none, PV1, PV2, PV3, PV1+PV2, "
        "PV1+PV3, PV2+PV3 and all. This says nothing about EAAB (LXP-LB-BR) or other firmware.",
    ),
    traced(
        [68, 73],
        "confirmed",
        "the write check takes the low byte as an hour (below 24) and the high byte as a minute "
        "(below 60).",
    ),
    traced([69], "confirmed", "reads back with the hour low and the minute high, as H68."),
    traced(
        [110],
        "confirmed",
        "a normal write that changes bit 0 or 15 is refused while input register 0 is 2 or more. "
        "Setting bit 1 also clears H21 bit 15, H103 and H179 bit 3.",
    ),
    traced(
        [113],
        "confirmed",
        "two 2-bit fields, one per byte. Only 0-3 can be written, and only while the status is 0 "
        "or 1. Writing 0 clears the high field; 1-3 changes the low one, "
        "which is forced to 1 in some states.",
        remove=["scale"],
        fields={
            "0-1": {"name": "composed_phase_set", "grade": "cloud-correlated"},
            "8-9": {"name": "composed_phase_detected", "grade": "cloud-correlated"},
        },
    ),
    traced(
        [115, 134],
        "limits confirmed, unit suggested",
        "accepts above 50000 for H115 and up to 60000 for H134, which fits 0.001 Hz.",
    ),
    traced(
        [179],
        "confirmed for bits 9 and 10, suggested for bit 3",
        "bits 9 and 10 are always stored equal, so charge and discharge control cannot differ "
        "(not tested on a device). Bit 3 is cleared when H103 is 0, which fits PV sell to grid.",
    ),
    traced(
        [226],
        "confirmed",
        "bits 10, 11 and 12 are cleared on some ODM types and older versions.",
    ),
    traced(
        [601, 603, 606],
        "confirmed",
        "no single-register handler; the address is only a word of the weekly schedule: H601 day "
        "6 slot 2 voltage, H603 day 6 slot 2 end, H606 day 7 slot 1 start.",
    ),
]


def override(entry: dict[str, Any]) -> None:
    for rule in (*OVERRIDES, *FIRMWARE):
        space, addresses, families = rule["at"]
        if space != entry["space"] or entry["address"] not in addresses:
            continue
        if entry["families"][0] not in families:
            continue
        change = rule.get("set", {})
        if GRADES.index(change.get("grade", GRADES[-1])) < GRADES.index(entry["grade"]):
            entry["conflicts"] = [c for c in entry.get("conflicts", []) if "lowered here" not in c]
        entry.update(change)
        for key in rule.get("remove", []):
            entry.pop(key, None)
        if rule.get("drop_fields"):
            entry.pop("fields", None)
        fields = {f.get("bits"): f for f in entry.get("fields", [])}
        for bits in rule.get("drop_bits", []):
            fields.pop(bits, None)
        for bits, part in rule.get("fields", {}).items():
            fields.setdefault(bits, {"bits": bits, "name": "", "grade": "inferred"}).update(part)
        if rule.get("fields"):
            entry["fields"] = sorted(
                fields.values(), key=lambda f: int((f.get("bits") or "99").split("-")[0])
            )
        for key in ("notes", "sources"):
            if rule.get(key):
                entry[key] = [*entry.get(key, []), *rule[key]]
        entry["conflicts"] = [*rule.get("conflicts", []), *entry.get("conflicts", [])]
        if not entry["conflicts"]:
            del entry["conflicts"]


# Registers whose scale was seen on a unit of the family; OVERRIDES says what was seen.
SCALE_SEEN = {
    ("inverter_holding", "EG4_OFFGRID"): {66, 115, 134, 176, 177},
    ("inverter_input", "EG4_OFFGRID"): {81, 82, 98},
    ("inverter_holding", "LXP"): {66, 74, 82, 103, 115, 134, 176, 177},
}


def cross_family(entries: list[dict[str, Any]]) -> None:
    """Flag a family whose documented scale a hybrid reading contradicts."""
    hybrid = next((e for e in entries if e["families"] == ["EG4_HYBRID"]), None)
    if not hybrid or hybrid["grade"] not in LIVE or "scale" not in hybrid:
        return
    for entry in entries:
        if entry is hybrid or "scale" not in entry:
            continue
        mine, theirs = (
            (entry["scale"], (entry.get("unit") or "").lower()),
            (hybrid["scale"], (hybrid.get("unit") or "").lower()),
        )
        if mine != theirs and mine[1] and theirs[1]:
            seen = entry["address"] in SCALE_SEEN.get((entry["space"], *entry["families"]), ())
            entry.setdefault("conflicts", []).append(
                f"EG4 hybrids read this in {hybrid['scale']:g} {hybrid['unit']} steps"
                + ("." if seen else "; not tested on this family.")
            )


# ------------------------------------------------------------------- assembly


def special(src: Sources) -> list[dict[str, Any]]:
    """Blocks and repeats that do not fit one entry per register."""
    out: list[dict[str, Any]] = []
    for row in src.weekly:
        start = int(row["register"].split("-")[0])
        kind = row["name"].split(": ")[1]
        common = {
            "space": "inverter_holding",
            "address": start,
            "name": f"weekly_{kind}",
            "words": 56,
            "encoding": "library layout: 7 days x 2 slots x (power, volt limit, start, end)",
            "access": "unverified",
            "notes": ["The library defines all 56 words but does not read them."],
        }
        out.append(
            {
                **common,
                "families": ["EG4_HYBRID"],
                "access": "RW-traced",
                "encoding": "7 days x 2 slots x (power low byte + SOC high byte, voltage, start, "
                "end); times as H68",
                "grade": "vendor-documented",
                "basis": "Layout: static trace of one FAAB-27 image (firmware-confirmed there). "
                "Which schedule: the portal names the block at its first address. All words "
                "read 0.",
                "scope": SCOPE["EG4_HYBRID"],
                "portal_keys": row["cloud_fields"],
                "notes": [
                    *common["notes"],
                    "On that image, dongle writes must be function 16 in blocks of eight words; "
                    "the RS485 writer has no handler.",
                ],
                "conflicts": [
                    "#454 grades the block cloud-correlated; that covers the start address only."
                ],
                "sources": ["454 cloud-correlated", "454 FIRMWARE", "452 A inferred", "449 S"],
            }
        )
        out.append(
            {
                **common,
                "families": ["EG4_OFFGRID", "LXP"],
                "grade": "inferred",
                "basis": "Library definition only.",
                "sources": ["449 S"],
            }
        )
    for (space, address), rows in sorted(src.live.items()):
        if space != "battery_input":
            continue
        fields = []
        for row in rows:
            scale = raw_scale(row.get("scale"))
            fields.append(
                {
                    **({"bits": {"low": "0-7", "high": "8-15"}[row["part"].split()[0]]}
                       if str(row.get("part", "")).split(" ")[0] in ("low", "high") else {}),
                    "name": row["name"].removeprefix("battery_"),
                    **({"portal_key": row["cloud_fields"][0]} if row.get("cloud_fields") else {}),
                    **({"scale": scale} if scale is not None else {}),
                    **({"unit": row["unit"]} if row.get("unit") else {}),
                    "grade": row["confidence"],
                }
            )  # fmt: skip
        base: dict[str, Any] = {
            "space": space,
            "address": address,
            "repeat": {"count": 4, "stride": 30},
        }
        first = rows[0]
        body: dict[str, Any] = {"name": first["name"]}
        if len(rows) == 1 and "bits" not in fields[0]:
            body |= {k: fields[0][k] for k in ("scale", "unit") if k in fields[0]}
        else:
            body = {"name": f"battery_packed_word_{first['offset']}", "fields": fields}
        if "ascii" in str(first.get("part", "")):
            body = {"name": first["name"], "words": 8, "encoding": "ASCII"}
        elif first.get("part") and "=" in first["part"]:
            body = {"name": first["name"], "encoding": first["part"]}
        out.append(
            {
                **base,
                **body,
                "families": ["EG4_HYBRID"],
                "access": "R",
                "grade": lowest(*(r["confidence"] for r in rows)),
                "basis": first["basis"],
                "scope": SCOPE["EG4_HYBRID"],
                "library_name": "; ".join(r["name"] for r in rows),
                **(
                    {"portal_keys": keys}
                    if (keys := [k for r in rows for k in r.get("cloud_fields", [])])
                    else {}
                ),
                "sources": [f"454 {first['confidence']}", "452 battery.csv", "449 B"],
            }
        )
        fallback = {k: v for k, v in body.items() if k != "fields"}
        if "fields" in body:
            fallback["fields"] = [
                {**{k: v for k, v in f.items() if k != "portal_key"}, "grade": "inferred"}
                for f in fields
            ]
        out.append(
            {
                **base,
                **fallback,
                "families": ["EG4_OFFGRID", "LXP"],
                "access": "R",
                "grade": "inferred",
                "basis": "Library definition only.",
                "sources": ["449 B"],
            }
        )
    out.append(
        {
            "space": "gridboss_holding",
            "address": 2032,
            "words": 67,
            "families": ["GRIDBOSS"],
            "name": "mirror_of_h253_h319",
            "access": "unverified",
            "grade": "inferred",
            "basis": "All 67 words equal H253-H319 in order. The portal names none of them.",
            "scope": SCOPE["GRIDBOSS"],
            "sources": ["454 inferred", "450 keeper and portal dump"],
        }
    )
    out.append(
        {
            "space": "gridboss_input",
            "address": 134,
            "words": 120,
            "families": ["GRIDBOSS"],
            "name": "mirror_of_holding_h134_h253",
            "access": "R",
            "grade": "inferred",
            "basis": "The keeper records these input words as a copy of holding H134-H253.",
            "sources": ["450 keeper L421"],
        }
    )
    tested = {
        "space": "inverter_holding",
        "address": 68,
        "families": ["EG4_OFFGRID"],
        "models": ["12000XP, 15 kW revision (H19 = 54)"],
        "name": "ac_charge_window_1_start",
        "fields": [
            {"bits": "0-7", "name": "hour", "grade": "owner-reported"},
            {"bits": "8-15", "name": "minute", "grade": "owner-reported"},
        ],
        "access": "RW-documented",
        "grade": "owner-reported",
        "basis": "The unit's own display was moved from 15:00 to 14:30 and back; the word read 15, "
        "7694 (0x1E0E) and 15.",
        "scope": "one unit, firmware ceaa-0709; H68 only",
        "conflicts": [
            "#450 grades this live-observed, #449 community-only because no cloud read was paired "
            "with it. Kept here: the display is an independent second reading of both bytes."
        ],
        "sources": ["450 keeper L291", "449 #766 #769"],
    }
    image = [
        {
            "space": "inverter_input",
            "address": address,
            **({"words": words} if words > 1 else {}),
            "families": ["EG4_OFFGRID"],
            "models": ["12000XP"],
            "name": name,
            "access": "R",
            "grade": "vendor-documented",
            "grade_covers": covers,
            **({"status": "unresolved"} if name.endswith("unknown") else {}),
            "basis": "Published static trace of one 12000XP firmware image.",
            "scope": "firmware ceaa-0709",
            "conflicts": [f"The 6000XP protocol table and the library call this {table}."],
            "sources": sources,
        }
        for address, words, name, covers, table, sources in (
            (21, 1, "composite_word_meaning_unknown", LAYOUT, "EPS S-phase voltage", ["449 FO"]),
            (22, 1, "composite_word_meaning_unknown", LAYOUT, "EPS T-phase voltage", ["449 FO"]),
            (123, 1, "arm_seconds_counter", "the counter and its nominal 1 Hz rate",
             "generator power", ["449 FG", "450 keeper L240"]),
            (124, 1, "status_word_meaning_unknown", LAYOUT, "generator energy today",
             ["449 FG", "450 keeper L243"]),
            (125, 2, "status_word_meaning_unknown", LAYOUT, "lifetime generator energy",
             ["449 FG", "450 keeper L244"]),
        )
    ]  # fmt: skip
    bench = {
        "space": "inverter_holding",
        "address": 20,
        "families": ["LXP"],
        "models": ["LXP-LB-BR (H19 = 44)"],
        "name": "pv_input_mode",
        "encoding": "low byte; the high byte read 0x02 every time on EAAB-2A2B",
        "fields": [
            {"bits": "0-7", "name": "pv_input_mode", "grade": "owner-reported"},
            {"bits": "8-15", "name": "meaning_unknown", "grade": "inferred"},
        ],
        "observed_values": {f"0x{512 + mode:04X}": f"portal code {mode}" for mode in range(8)},
        "status": "unresolved",
        "access": "refused",
        "grade": "inferred",
        "grade_covers": "the whole word; the low byte alone is owner-reported",
        "basis": "The owner set all eight modes in the portal and read 0x0200 to 0x0207 locally "
        "(eg4_web_monitor #798, 2026-12-22).",
        "scope": "one site, firmware EAAB-2A2B, inverters in parallel for three-phase 127/220 V",
        "notes": [
            "Still open: what the high byte means, other firmware versions, other wiring, and "
            "whether a local write must keep 0x02. The owner suspects the three-phase parallel "
            "wiring, but the same units read 0 on EAAB-2728 with the same holding 112 and 113 "
            "(#603), so the wiring alone is probably not the cause.",
            "Two other LXP-LB-BR units, wired two-phase, show portal code 4 as PV1 and PV2. Those "
            "are decoded values and say nothing about the high byte.",
            "An earlier write of 0 over the dongle was acknowledged and the word still read 512 "
            "(#798).",
            "The LXPUS810K dump (firmware EAAB-2626) shows 0, probably from the same owner's "
            "LXP-LB-BR 10kW. That is the portal's decoded value, not the raw word.",
        ],
        "conflicts": [H20_NOTE],
        "sources": [
            "450 #798 #799",
            "449 #798 #799",
            "452 README",
            "454 REPORT H20",
            "docs/inverters LXPUS810K",
            "pylxpweb #121 #126",
        ],
    }
    return [*out, tested, *image, bench, *owner_reports()]


def owner_reports() -> list[dict[str, Any]]:
    """Off-grid registers that an owner checked on a named unit."""
    sweep = {"scope": "one unit, firmware ceaa-0709, device type 54", "sources": ["eg4 #196"]}
    pairs = {
        11: ("discharge_power", "1415 W, portal 1401 W, 38 s apart."),
        153: ("ac_couple_power", "1409 W, portal 1398 W; 0 W at night, portal 1 W."),
        170: ("output_power", "1324 W, portal EPS load 1338 W, 38 s apart."),
    }
    common = {"families": ["EG4_OFFGRID"], "models": ["12000XP"]}
    word = {"space": "inverter_holding", "address": 110, "name": "system_function_word"}
    return [
        *(
            {
                "space": "inverter_input",
                "address": address,
                **common,
                "name": name,
                "scale": 1,
                "unit": "W",
                "access": "R",
                "grade": "owner-reported",
                "basis": f"Local read {text}",
                **sweep,
            }
            for address, (name, text) in pairs.items()
        ),
        {
            **word,
            **common,
            "fields": [{"bits": "15", "name": "battery_eco_enable", "grade": "owner-reported"}],
            "access": "RW-documented",
            "grade": "owner-reported",
            "grade_covers": "bit 15 only",
            "basis": "Local writes of bit 15 switched ECO off and on; the word moved between "
            "0x8080 and 0x0080.",
            "scope": "one unit, 12000XP",
            "sources": ["eg4 #196 #220"],
        },
        {
            "space": "inverter_holding",
            "address": 234,
            **common,
            "models": ["6000XP"],
            "name": "quick_charge_minute",
            "scale": 1,
            "unit": "min",
            "access": "RW-recorded",
            "grade": "owner-reported",
            "basis": "A portal quick-charge start moved only this word, 0 to 60. A local write of "
            "60 started the countdown and 0 stopped it.",
            "scope": "one unit, firmware ccaa-1E1515",
            "notes": [
                "Writing minutes here starts the charge. On hybrids holding 233 bit 0 starts it "
                "and this word is only the duration, so an idle write is not harmless here."
            ],
            "sources": ["eg4 #745"],
        },
    ]


ORDER = [
    "space",
    "address",
    "words",
    "repeat",
    "families",
    "models",
    "name",
    "scale",
    "unit",
    "signed",
    "encoding",
    "fields",
    "observed_values",
    "access",
    "grade",
    "grade_covers",
    "status",
    "basis",
    "scope",
    "vendor_name",
    "vendor_range",
    "portal_keys",
    "library_name",
    "notes",
    "conflicts",
    "sources",
]


def assemble(src: Sources) -> list[dict[str, Any]]:
    entries = special(src)
    covered = {(e["space"], a) for e in entries if e.get("words", 1) > 56
               for a in range(e["address"], e["address"] + e["words"])}  # fmt: skip
    keys = {(s, r[2]) for s, (d, k, _) in SPACES.items() for r in src.opus if r[:2] == (d, k)}
    keys |= {key for key in src.live if key[0] != "battery_input"}
    keys |= {(s, a) for s, v in SPACES.items() for (c, a) in src.codex if c == v[2] and a < 5000}
    for space, address in sorted(keys - covered):
        if space == "inverter_holding" and 500 <= address <= 723 and address not in (601, 603, 606):
            continue
        if high_word(src, space, address):
            continue
        families = ("GRIDBOSS",) if space.startswith("gridboss") else INVERTER
        built = [e for f in families if (e := build(src, space, address, f))]
        for entry in built:
            override(entry)
            settle(entry)
        cross_family(built)
        groups: list[dict[str, Any]] = []
        for entry in built:
            same = [k for k in ORDER if k not in ("families", "sources")]
            twin = next((g for g in groups if all(g.get(k) == entry.get(k) for k in same)), None)
            if twin:
                twin["families"] += entry["families"]
                twin["sources"] = list(dict.fromkeys([*twin["sources"], *entry["sources"]]))
            else:
                groups.append(entry)
        entries += groups
    spaces = [*SPACES, "battery_input"]
    entries.sort(key=lambda e: (spaces.index(e["space"]), e["address"], "models" not in e))
    return [{k: e[k] for k in ORDER if k in e} for e in entries]


def high_word(src: Sources, space: str, address: int) -> bool:
    """The second word of a 32-bit value; its first word carries the entry."""
    if (space, address) in src.library or space.endswith("holding"):
        return False
    low = src.library.get((space, address - 1), [])
    return any(d.bit_width == 32 for d in low)


LIBRARY = {"bits", "name", "library_name", "grade"}


def settle(entry: dict[str, Any]) -> None:
    """A packed word takes the grade of its weakest field; library-only ones do not count."""
    fields = [
        f for f in entry.get("fields", []) if "library_name" not in f or len(f.keys() - LIBRARY) > 0
    ]
    if fields:
        entry["grade"] = lowest(entry["grade"], *(f["grade"] for f in fields))


def expand(entry: dict[str, Any], *, slots: bool = True) -> set[int]:
    repeat = entry.get("repeat") if slots else None
    repeat = repeat or {"count": 1, "stride": 0}
    return {
        entry["address"] + slot * repeat["stride"] + word
        for slot in range(repeat["count"])
        for word in range(entry.get("words", 1))
    }


def coverage(entries: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Registers per space and family, each counted once at its best grade.

    A battery word counts once, not once per slot: three modules per inverter
    were seen, and nothing distinguishes the slots.
    """
    best: dict[tuple[str, str], dict[int, str]] = defaultdict(dict)
    for entry in entries:
        for family in entry["families"]:
            table = best[entry["space"], family]
            for address in expand(entry, slots=False):
                old = table.get(address)
                if old is None or GRADES.index(entry["grade"]) < GRADES.index(old):
                    table[address] = entry["grade"]
    return {
        f"{space}/{family}": {g: Counter(table.values())[g] for g in GRADES}
        for (space, family), table in best.items()
    }


WINDOWS = {
    "inverter_holding": [(0, 849)],
    "inverter_input": [(0, 499)],
    "battery_input": [(5000, 5121)],
    "gridboss_holding": [(0, 380), (2032, 2104)],
    "gridboss_input": [(0, 253)],
}


def unmapped(entries: list[dict[str, Any]]) -> dict[str, list[list[int]]]:
    out = {}
    for space, windows in WINDOWS.items():
        for family in ("GRIDBOSS",) if space.startswith("gridboss") else INVERTER:
            used: set[int] = set()
            for entry in entries:
                if entry["space"] == space and family in entry["families"]:
                    used |= expand(entry)
            ranges: list[list[int]] = []
            for low, high in windows:
                for address in range(low, high + 1):
                    if address in used:
                        continue
                    if ranges and ranges[-1][1] == address - 1:
                        ranges[-1][1] = address
                    else:
                        ranges.append([address, address])
            out[f"{space}/{family}"] = ranges
    return out


def flow(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return yaml.safe_dump(
        value, default_flow_style=True, sort_keys=False, allow_unicode=True, width=10**9
    ).removesuffix("\n").removesuffix("...").rstrip()  # fmt: skip


HEADER = {
    "schema": 1,
    "status": "research; not a safe basis for generating controls or polling plans",
    "address_base": "zero-based decimal; function 3 for holding, 4 for input",
    "decode": "value = raw * scale; bit 0 is the least significant bit",
    "sources": {
        pr: {
            "pr": f"{REPO}/pull/{pr}",
            "file": f"{REPO}/blob/{PINS[pr]}/{path}",
            "what": what,
        }
        for pr, path, what in (
            ("449", "docs/registers/codex/register-map.yaml", "Codex map; keys in its REPORT.md"),
            ("450", "docs/registers/register-map.json", "Opus map; vendor pages, keeper lines"),
            (
                "452",
                "docs/registers/live-codex/README.md",
                "Codex live data: A 18KPV, B FlexBOSS21, G GridBOSS",
            ),
            ("454", OBS_454, "Opus live data; FIRMWARE is FIRMWARE.md beside it"),
        )
    },
    "families": {
        "EG4_HYBRID": "12KPV, 18KPV, FlexBOSS. Live data: one 18KPV and one FlexBOSS21.",
        "EG4_OFFGRID": "6000XP, 12000XP, SNA. No live data of our own; entries with models rest on "
        "owner reports or a firmware trace.",
        "LXP": "EU and US documents. Portal dumps from two LXP-EU 12K and from one unit filed as "
        "LXPUS810K, which is probably an LXP-LB-BR, so there is no dump from a confirmed US unit. "
        "For LXP-LB-BR, only holding 20 has evidence of its own.",
        "GRIDBOSS": "Live data: one GridBOSS.",
    },
    "grades": {
        "live-confirmed": "A nonzero decode was seen live and checked a second way on the same "
        "family, or a recorded setting change moved it.",
        "owner-reported": "The owner of a named unit published reads that match a second source, "
        "or a setting change that moved the word. We did not read it ourselves, and it covers that "
        "model and firmware only.",
        "cloud-correlated": "A cloud field is tied to the register, but one value, a zero or a "
        "look-alike leaves part of the decode open.",
        "vendor-documented": "The protocol table for that family lists it, or a published static "
        "trace of that family's firmware shows it (the basis says which).",
        "inferred": "Library definition, another family's table, a bare portal label or reasoning.",
    },
    "enumerations": {
        "pv_input_mode": {
            "note": "Three published, incompatible variants of inverter holding 20 (#449 REPORT), "
            "and the 12000XP's own menu (#454 FIRMWARE). The portal of an LXP-LB-BR lists the "
            "12KHybrid names (eg4 #798). The 6000XP behaves like the 12000XP but has no menu "
            "text. Nothing ties a variant to EU or US firmware, so do not pick one automatically.",
            "12000XP menu": {
                0: "DC source input",
                1: "NULL (unused)",
                2: "NULL (unused)",
                3: "Same for 2 MPPTs",
                4: "PV1,PV2,independent",
            },
            "two inputs": {0: "none", 1: "PV1", 2: "PV2", 3: "parallel", 4: "separate"},
            "12KHybrid": {
                0: "none",
                1: "PV1",
                2: "PV2",
                3: "PV3",
                4: "PV1 and PV2",
                5: "PV1 and PV3",
                6: "PV2 and PV3",
                7: "all",
            },
            "TriP 6-20k": {
                0: "independent strings",
                1: "1 and 2 in parallel",
                2: "1 and 3 in parallel",
                3: "2 and 3 in parallel",
                4: "all in parallel",
            },
        }
    },
    "access": {
        "R": "Input register, or read-only in the library.",
        "RW-recorded": "A setting change with restore is on record for this family.",
        "RW-traced": "The write check was read from this family's firmware.",
        "RW-documented": "A table or the library lists it as writable; no write is on record.",
        "unverified": "Nothing says whether it can be written.",
        "refused": "Do not write.",
    },
}


def render_yaml(entries: list[dict[str, Any]]) -> str:
    lines = [
        "# Generated by scripts/consolidate_register_map.py. See REGISTERS.md.",
        yaml.safe_dump(HEADER, sort_keys=False, allow_unicode=True, width=100).rstrip(),
        "coverage:",
        *(f"  {key}: {flow(counts)}" for key, counts in coverage(entries).items()),
        "unmapped:",
        *(f"  {key}: {flow(ranges)}" for key, ranges in unmapped(entries).items()),
        "registers:",
    ]
    for entry in entries:
        prefix = "- "
        for key, value in entry.items():
            if key in ("fields", "notes", "conflicts"):
                lines.append(f"{prefix}{key}:")
                lines += [f"  - {flow(item)}" for item in value]
            else:
                lines.append(f"{prefix}{key}: {flow(value)}")
            prefix = "  "
    return "\n".join(lines) + "\n"


def coverage_table(entries: list[dict[str, Any]]) -> str:
    rows = [
        "| Space | Family | Live-confirmed | Owner-reported | Cloud-correlated |"
        " Vendor-documented | Inferred | Total |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    total: Counter[str] = Counter()
    for key, counts in coverage(entries).items():
        space, family = key.split("/")
        total.update(counts)
        cells = " | ".join(str(counts[g]) for g in GRADES)
        rows.append(f"| {space.replace('_', ' ')} | {family} | {cells} | {sum(counts.values())} |")
    cells = " | ".join(f"**{total[g]}**" for g in GRADES)
    rows.append(f"| **All** | | {cells} | **{sum(total.values())}** |")
    return "\n".join(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the files are out of date")
    args = parser.parse_args()
    entries = assemble(Sources())
    overview = OUT / "REGISTERS.md"
    text = overview.read_text() if overview.exists() else "<!-- coverage -->\n<!-- /coverage -->\n"
    text = re.sub(
        r"(<!-- coverage -->\n).*?(<!-- /coverage -->)",
        lambda m: f"{m[1]}\n{coverage_table(entries)}\n\n{m[2]}",
        text,
        flags=re.S,
    )
    wanted = {OUT / "register-map.yaml": render_yaml(entries), overview: text}
    if args.check:
        stale = [p.name for p, body in wanted.items() if not p.exists() or p.read_text() != body]
        print("out of date: " + ", ".join(stale) if stale else "up to date")
        return bool(stale)
    OUT.mkdir(parents=True, exist_ok=True)
    for path, body in wanted.items():
        path.write_text(body)
    print(f"{len(entries)} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
