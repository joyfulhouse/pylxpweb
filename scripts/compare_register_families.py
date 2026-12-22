#!/usr/bin/env python3
"""Compare the off-grid and LXP register entries with the EG4 hybrid ones.

Writes docs/registers/family-comparison.yaml and the summary table in FAMILIES.md.
Location, encoding and meaning are judged separately, because one can hold without
the others. The labels are not grades and change no grade in register-map.yaml.

Usage: uv run python scripts/compare_register_families.py [--check]
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from typing import Any

import consolidate_register_map as base
import yaml

AXES = ("location", "encoding", "meaning")
LABELS = {
    "supported": "A live read, a setting change or a firmware trace from this family agrees with "
    "the hybrids.",
    "documented": "Both families have a source of their own and they agree. This family's source "
    "is its protocol table. The tables share a template, so this is weaker than supported.",
    "family-inferred": "At least one of the two families has no source of its own. The hybrid "
    "decode is assumed, not checked.",
    "open": "The sources conflict or stop short, and no reading settles it.",
    "differs": "Evidence from this family contradicts the hybrids.",
    "absent": "A decoded firmware image of this family does not implement the address.",
}
SPACES = ("inverter_holding", "inverter_input", "battery_input")
FAMILIES = ("EG4_OFFGRID", "LXP")
HYBRID = "EG4_HYBRID"

# Holding registers whose value picks a mode, so a matching name does not settle the meaning.
MODES = {16, 20, 59, 112, 113, 145, 146, 203, 205}
# Input registers that hold codes or packed states.
CODES = {0, 60, 62, 77, 80, *range(85, 96), 99, 100, 105, 113, 174}

# FC04 cases in the ceaa-0709 image (eg4_web_monitor OFFGRID_GENERATOR_REGISTERS.md, section 2).
CEAA_INPUTS = {
    a
    for low, high in (
        (0, 29), (31, 43), (46, 77), (79, 108), (113, 113), (115, 138), (140, 153), (170, 170),
        (174, 174), (193, 204), (210, 213), (232, 235), (520, 598),
    )
    for a in range(low, high + 1)
}  # fmt: skip

# Raw words of one 12000XP (eg4 #659) that match the portal values of another
# (docs/inverters/SNA12KUS_52XXXXXX68) at the scale the hybrids use.
RAW_MATCH = {
    22, 23, 24, 25, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 38, 40, 42, 43, 44, 45, 60, 63, 64, 65,
    91, 99, 100, 107, 109, 144, 158, 159, 160, 169, 204, 213, 214, 220, 221, 222, 223, 227, 228,
    229,
}  # fmt: skip
RAW_MATCH_NOTE = (
    "Raw word on one 12000XP and portal value on another give the hybrid scale "
    "(eg4 #659, SNA dump)."
)

# Table names that differ but were read one by one and describe the same register. Most are
# spellings; the bit words have a longer list in one table.
SAME_REGISTER = {
    "inverter_holding": {8, 11, 21, 55, 56, 69, 101, 102, 110, 179, 201, *range(213, 218),
                         *range(220, 224)},
    "inverter_input": {77},
}  # fmt: skip

# Local raw words of one SNA PRO-EU 6.5K (CHAA-0606, eg4 #760) that match the same unit's portal
# values at the scale the hybrids use.
PRO_EU_MATCH = {
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 38, 40, 42, 43, 44, 45, 55, 56, 57,
    58, 60, 63, 64, 65, 67, 75, 83, 90, 91, 99, 100, 101, 102, 105, 107, 109, 125, 144, 158, 159,
    160, 169, 194, 195, 196, 197, 198, 201, 202, 204, 213, 214, 215, 216, 217, 220, 221, 222, 223,
    227, 228, 229, 253, 254,
}  # fmt: skip
PRO_EU_NOTE = "Raw word and portal value on one SNA PRO-EU give the hybrid scale (eg4 #760)."
# The same dump, where hybrids only read 0 and so show no scale of their own.
PRO_EU_LOCATION = {113, 119, 146, 148, 149, 150, 162, 164, 168}

Verdict = dict[str, Any]


def verdict(location: str, encoding: str, meaning: str, why: str) -> Verdict:
    return {"location": location, "encoding": encoding, "meaning": meaning, "why": why}


H, INPUT = "inverter_holding", "inverter_input"
JUDGED: dict[tuple[str, str, int], Verdict] = {
    **{("EG4_OFFGRID", H, a): {"location": "supported", "encoding": "supported",
                               "why": RAW_MATCH_NOTE} for a in RAW_MATCH},
    **{("EG4_OFFGRID", H, a): {"location": "supported", "encoding": "supported",
                               "why": PRO_EU_NOTE}
       for a in PRO_EU_MATCH},
    **{("EG4_OFFGRID", H, a): {"location": "supported",
                               "why": "Raw word and portal value agree on one SNA PRO-EU (eg4 "
                               "#760). Hybrids read 0."}
       for a in PRO_EU_LOCATION},
    **{("EG4_OFFGRID", H, a): {"location": "supported", "encoding": "supported",
                               "why": "Hour in the low byte, minute in the high byte on one SNA "
                               "PRO-EU, as its portal shows (eg4 #760)."}
       for a in (69, 77, 85, 152, 153)},
    ("EG4_OFFGRID", H, 0): verdict(
        "supported", "supported", "differs",
        "Bits 5-7 hold the power rating code, but code 6 is a different rating on an 18KPV, a "
        "12000XP and a 6000XP. Read it with holding 19."),
    ("EG4_OFFGRID", H, 19): verdict(
        "supported", "supported", "documented",
        "The hybrid packing gives ODM 4, code 54 for 2102 (12000XP) and machine 2, code 6 for "
        "16390 (SNA PRO-EU), which its portal also shows."),
    ("EG4_OFFGRID", H, 115): verdict(
        "supported", "differs", "documented",
        "Raw 5020 on a 50 Hz SNA PRO-EU is 50.20 Hz in 0.01 Hz steps; hybrids use 0.001 Hz "
        "(60040 for 60.04 Hz)."),
    ("EG4_OFFGRID", H, 120): verdict(
        "supported", "supported", "open",
        "Raw 154 splits into the fields the SNA PRO-EU portal shows, but AC charge type 5 is "
        "outside the hybrid list (0-3)."),
    ("EG4_OFFGRID", H, 134): verdict(
        "supported", "differs", "documented",
        "Raw 4980 on a 50 Hz SNA PRO-EU is 49.80 Hz in 0.01 Hz steps; hybrids use 0.001 Hz."),
    **{("EG4_OFFGRID", H, a): verdict(
        "open", "open", "open",
        "The CEAA trace says the holding handler jumps from 229 to 234, yet the portal has names "
        "here.") for a in (230, 232)},
    ("EG4_OFFGRID", H, 20): verdict(
        "documented", "open", "open",
        "A 12000XP reads raw 4 and its portal shows 4, with a zero high byte. No mode change is on "
        "record for any off-grid unit."),
    ("EG4_OFFGRID", H, 21): verdict(
        "documented", "documented", "differs",
        "Bit 7 (AC charge) is stored but unused on the CEAA and CCAA images. That it gates "
        "charging on hybrids rests on the portal, not on a trace."),
    ("EG4_OFFGRID", H, 22): verdict(
        "supported", "supported", "open",
        "Scale matches on two models. The SNA PRO-EU has 80 V, but 12000XP units have 6.5 V, far "
        "below the documented 90-500 V."),
    ("EG4_OFFGRID", H, 66): verdict(
        "supported", "differs", "open",
        "Raw 100 with portal value 100 on the same SNA PRO-EU, where the hybrid scale gives 10; a "
        "12000XP also reads raw 100. The CEAA and CCAA images refuse more than 100. Percent fits, "
        "but no measured charge power confirms it."),
    ("EG4_OFFGRID", H, 67): verdict(
        "supported", "supported", "differs",
        "The charge stop on hybrids. Off-grid images stop on holding 161. This word is 0 on two "
        "12000XP units and a copy of holding 161 on an SNA PRO-EU (eg4 #760)."),
    ("EG4_OFFGRID", H, 68): verdict(
        "supported", "supported", "supported",
        "Display and raw word moved together on one 12000XP (eg4 #766); a portal change moved it "
        "on an SNA PRO-EU (eg4 #760)."),
    ("EG4_OFFGRID", H, 74): verdict(
        "documented", "open", "documented",
        "Percent in both protocol tables, 0.1 kW on hybrids. Off-grid units read 0, and H66 shows "
        "that the hybrid unit cannot be assumed."),
    ("EG4_OFFGRID", H, 82): verdict(
        "documented", "open", "documented", "As holding 74."),
    ("EG4_OFFGRID", H, 101): verdict(
        "supported", "supported", "documented",
        "Raw 140 with a BMS limit of 140.0 A on the same 12000XP (eg4 #659)."),
    ("EG4_OFFGRID", H, 103): verdict(
        "documented", "open", "documented", "As holding 74."),
    ("EG4_OFFGRID", H, 110): verdict(
        "supported", "supported", "documented",
        "Bit 15 switched ECO on a 12000XP (eg4 #220). The other bits rest on the tables, and the "
        "6000XP table names five that the 18KPV table does not."),
    ("EG4_OFFGRID", H, 161): verdict(
        "supported", "supported", "differs",
        "The active charge stop on the CEAA and CCAA images. On two hybrids a write is "
        "acknowledged and the word stays 0 (eg4 #570)."),
    ("EG4_OFFGRID", H, 176): verdict(
        "supported", "open", "documented",
        "0.1 kW on an SNA PRO-EU, as on hybrids: raw 90, portal 9. A 12000XP reads raw 240 and "
        "another's portal shows 2400, which do not fit one unit."),
    ("EG4_OFFGRID", H, 177): verdict(
        "supported", "differs", "documented",
        "Raw 7370 with portal value 7370 on the same SNA PRO-EU, and raw 15000 on a 12000XP: "
        "watts, where hybrids use 0.1 kW."),
    ("EG4_OFFGRID", H, 179): verdict(
        "supported", "documented", "documented",
        "Bit 11 was set while the portal reported AC coupling on (eg4 #196). Bit 3 has two names."),
    ("EG4_OFFGRID", H, 233): verdict(
        "absent", "absent", "absent",
        "The CEAA image rejects the address. The CCAA image has it but passes on only bits 1 and "
        "2, so the hybrid quick-charge bit is not used."),
    ("EG4_OFFGRID", H, 234): verdict(
        "supported", "supported", "differs",
        "On a 6000XP a nonzero value starts the charge (eg4 #745). On hybrids holding 233 bit 0 "
        "starts it and this word is the duration."),
    **{("EG4_OFFGRID", INPUT, a): verdict("supported", "supported", "supported", why)
       for a, why in (
        (4, "52.8 V on a 12000XP with the inverter's own battery sample at 52.8 V (eg4 #659)."),
        (5, "SOC 39 with 109 of 280 Ah left on the same 12000XP (eg4 #659)."),
        (11, "1415 W, portal 1401 W (eg4 #196)."),
        (12, "239.8 V, the two legs add up to 240.1 V (eg4 #659)."),
        (20, "218.6 V, the two legs add up to 219.3 V (eg4 #659); traced as a voltage."),
        (24, "1327 W, the two legs add up to 1323 W (eg4 #659); traced."),
        (81, "140.0 A with holding 101 at 140 A (eg4 #659)."),
        (82, "140.0 A, as input 81; the 0.01 A in the table would make it 14 A (eg4 #659)."),
        (98, "-17.1 A at 52.8 V is the 903 W that input 11 shows (eg4 #659)."),
        (127, "With input 128, adds up to input 20 (eg4 #659)."),
        (128, "With input 127, adds up to input 20 (eg4 #659)."),
        (129, "1031 W + 296 W, portal 1338 W (eg4 #196); traced."),
        (130, "1031 W + 296 W, portal 1338 W (eg4 #196); traced."),
        (153, "1409 W, portal 1398 W (eg4 #196); traced."),
        (170, "1324 W, portal 1338 W (eg4 #196); traced."),
        (48, "Inputs 54 + 58 - 48 give 5256.8 kWh, portal total usage 5259.4 kWh (eg4 #659)."),
        (54, "Inputs 54 + 58 - 48 give 5256.8 kWh, portal total usage 5259.4 kWh (eg4 #659)."),
        (58, "Inputs 54 + 58 - 48 give 5256.8 kWh, portal total usage 5259.4 kWh (eg4 #659)."),
        (69, "Rose 5,624,612 s between two captures about 65 days apart (eg4 #659)."),
        (121, "Traced as the generator voltage on the 12000XP image; reads 0 with no generator."),
        (122, "Traced as the generator frequency on the 12000XP image; reads 0 with no generator."),
    )},
    ("EG4_OFFGRID", "battery_input", 5008): verdict(
        "supported", "supported", "supported",
        "Raw 5396, 53.96 V, next to a readable module serial on a 6000XP (eg4 #739)."),
    **{("EG4_OFFGRID", INPUT, a): verdict(
        "open", "open", "open",
        "Grid leg voltage on a 12000XP: 120.0 V and 120.1 V, input 12 reads 239.8 V (eg4 #659). "
        "The tested hybrids read 0.") for a in (193, 194)},
    ("EG4_OFFGRID", INPUT, 14): verdict(
        "open", "open", "open",
        "2355.3 V on a 12000XP in two captures 65 days apart. Unknown on hybrids too."),
    ("EG4_OFFGRID", INPUT, 13): verdict(
        "open", "open", "open", "Unknown on hybrids; not read on a named off-grid unit."),
    **{("EG4_OFFGRID", INPUT, a): verdict(
        "differs", "differs", "differs",
        "Not a voltage on either family, and the two images build the word differently.")
       for a in (21, 22)},
    ("EG4_OFFGRID", INPUT, 25): verdict(
        "supported", "supported", "differs",
        "Measured on the 12000XP image, calculated from volts and amps on FAAB-27."),
    ("EG4_OFFGRID", INPUT, 123): verdict(
        "differs", "differs", "differs",
        "A seconds counter on the 12000XP image and in live reads; generator power on hybrids."),
    **{("EG4_OFFGRID", INPUT, a): verdict(
        "differs", "differs", "differs",
        "Status words on the 12000XP image; generator energy in the tables.") for a in (124, 125)},
    ("EG4_OFFGRID", INPUT, 131): verdict(
        "differs", "differs", "differs",
        "L1 apparent power on the 12000XP image; a directional power on FAAB-27."),
    ("EG4_OFFGRID", INPUT, 132): verdict(
        "differs", "differs", "differs",
        "L2 apparent power on the 12000XP image; an event counter on FAAB-27."),
    ("LXP", H, 20): verdict(
        "supported", "differs", "supported",
        "On one LXP-LB-BR (EAAB-2A2B) the low byte follows the portal mode and the high byte stays "
        "0x02; hybrids have a zero high byte (eg4 #798). Code 4 has the hybrid label there."),
    ("LXP", H, 103): verdict(
        "supported", "supported", "documented",
        "Raw 121 shown as 12.1 kW on an LXP-LB (eg4 #274)."),
}  # fmt: skip


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower().replace("℃", "celsius"))


def table_names(src: base.Sources, space: str, address: int, family: str) -> set[str]:
    if space not in base.SPACES:
        return set()
    return {norm(r["name"]) for r in base.vendor_rows(src, space, address, family)}


def judge(
    src: base.Sources, space: str, address: int, family: str, hybrid: Any, other: Any
) -> Verdict:
    """The labels that follow from the sources alone; JUDGED replaces them where it has more."""
    mine = table_names(src, space, address, family)
    theirs = table_names(src, space, address, HYBRID)
    own = bool(mine) and hybrid["grade"] != "inferred" and hybrid.get("status") != "unresolved"
    if not own:
        labels = dict.fromkeys(AXES, "family-inferred")
    else:
        same = theirs == mine if theirs else hybrid["name"] == other["name"]
        judged = "location" in JUDGED.get((family, space, address), {})
        if not same and not judged and address not in SAME_REGISTER.get(space, ()):
            raise SystemExit(f"{family} {space} {address}: names differ, add a judgement")
        scales = {hybrid.get("scale"), other.get("scale")} - {None}
        encoding = "open" if len(scales) > 1 else "documented"
        codes = MODES if space == H else CODES
        meaning = "family-inferred" if address in codes else "documented"
        labels = {"location": "documented", "encoding": encoding, "meaning": meaning}
    if family == "EG4_OFFGRID" and space == INPUT and address not in CEAA_INPUTS:
        labels = {**dict.fromkeys(AXES, "absent"), "why": "Not in the 12000XP image (ceaa-0709)."}
    return {**labels, **JUDGED.get((family, space, address), {})}


def compare() -> list[dict[str, Any]]:
    src = base.Sources()
    index: dict[tuple[str, int, str], dict[str, Any]] = {}
    for entry in base.assemble(src):
        if "models" not in entry:
            for family in entry["families"]:
                index[entry["space"], entry["address"], family] = entry
    rows = []
    for space in SPACES:
        for address in sorted({a for s, a, f in index if s == space and f == HYBRID}):
            hybrid = index[space, address, HYBRID]
            row: dict[str, Any] = {"space": space, "address": address, "name": hybrid["name"]}
            row["hybrid_grade"] = hybrid["grade"]
            for family in FAMILIES:
                other = index.get((space, address, family))
                if other:
                    row[family] = {
                        "grade": other["grade"],
                        **judge(src, space, address, family, hybrid, other),
                    }
            if len(row) > 4:
                rows.append(row)
    return rows


def names_only(labels: Verdict) -> bool:
    return not {"differs", "open", "absent"} & {labels[axis] for axis in AXES}


def lowered(rows: list[dict[str, Any]], family: str) -> dict[str, list[tuple[str, int]]]:
    """Entries graded below the hybrid one with nothing against them, by what backs them."""
    out: dict[str, list[tuple[str, int]]] = {
        "supported": [], "documented": [], "family-inferred": []
    }  # fmt: skip
    rank = base.GRADES.index
    for row in rows:
        labels = row.get(family)
        if not labels or not names_only(labels):
            continue
        if rank(labels["grade"]) > rank(row["hybrid_grade"]):
            out[labels["location"]].append((row["space"], row["address"]))
    return out


def ranges(addresses: list[int]) -> str:
    spans: list[list[int]] = []
    for address in sorted(addresses):
        if spans and spans[-1][1] == address - 1:
            spans[-1][1] = address
        else:
            spans.append([address, address])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


SHORT = {"inverter_holding": "H", "inverter_input": "I", "battery_input": "B"}


def tables(rows: list[dict[str, Any]]) -> str:
    out = []
    for family in FAMILIES:
        out += [
            f"**{family} against EG4_HYBRID**",
            "",
            "| Space | Axis | " + " | ".join(LABELS) + " | Shared |",
            "|---|---|" + "---:|" * (len(LABELS) + 1),
        ]
        for space in SPACES:
            for axis in AXES:
                found = Counter(
                    r[family][axis] for r in rows if r["space"] == space and family in r
                )
                cells = " | ".join(str(found[label]) for label in LABELS)
                name = space.replace("_", " ")
                out.append(f"| {name} | {axis} | {cells} | {sum(found.values())} |")
        out.append("")
    out += [
        "Entries graded below the hybrid one although nothing contradicts them:",
        "",
        "| Family | What backs the location | Count | Addresses |",
        "|---|---|---:|---|",
    ]
    for family in FAMILIES:
        for label, items in lowered(rows, family).items():
            if not items:
                continue
            where = "; ".join(
                f"{SHORT[space]} {ranges([a for s, a in items if s == space])}"
                for space in SPACES
                if any(s == space for s, _ in items)
            )
            out.append(f"| {family} | {label} | {len(items)} | {where} |")
    return "\n".join(out)


def render(rows: list[dict[str, Any]]) -> str:
    head = {
        "schema": 1,
        "status": "research; the labels are not grades and change none",
        "compared_with": HYBRID,
        "labels": LABELS,
    }
    lines = [
        "# Generated by scripts/compare_register_families.py. See FAMILIES.md.",
        yaml.safe_dump(head, sort_keys=False, allow_unicode=True, width=100).rstrip(),
        "registers:",
    ]
    for row in rows:
        plain = {k: v for k, v in row.items() if k not in FAMILIES}
        lines.append(f"- {base.flow(plain)[1:-1].replace(', ', chr(10) + '  ')}")
        lines += [f"  {f}: {base.flow(row[f])}" for f in FAMILIES if f in row]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the files are out of date")
    args = parser.parse_args()
    rows = compare()
    page = base.OUT / "FAMILIES.md"
    text = re.sub(
        r"(<!-- families -->\n).*?(<!-- /families -->)",
        lambda m: f"{m[1]}\n{tables(rows)}\n\n{m[2]}",
        page.read_text() if page.exists() else "<!-- families -->\n<!-- /families -->\n",
        flags=re.S,
    )
    wanted = {base.OUT / "family-comparison.yaml": render(rows), page: text}
    if args.check:
        stale = [p.name for p, body in wanted.items() if not p.exists() or p.read_text() != body]
        print("out of date: " + ", ".join(stale) if stale else "up to date")
        return bool(stale)
    for path, body in wanted.items():
        path.write_text(body)
    print(f"{len(rows)} addresses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
