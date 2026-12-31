#!/usr/bin/env python3
"""Build docs/registers/register-map.json and REGISTER_MAP.md from graded evidence.

Every claim in the map comes from one of five inputs and keeps its source:

- ``docs/registers/evidence/vendor-*.json``: names, units, ranges and bits read
  from vendor protocol documents (cited by URL and SHA-256);
- ``docs/inverters/*.md``: the portal's own parameter names per register;
- ``docs/registers/evidence/keeper.json``: graded rows of the eg4_web_monitor
  llmwiki register keeper, including its firmware traces and toggle captures;
- ``docs/registers/evidence/`` ``curated.json``, ``live-*.json`` and
  ``community-*.json``: single observations and community lists;
- the register definitions in ``pylxpweb.registers``.

``disputes.json`` lists claims that better evidence contradicts. They stay in
the map, marked, but no longer count towards a register's grade.

Usage: ``uv run python scripts/build_register_map.py [--check]``
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from pylxpweb.registers.gridboss import GRIDBOSS_REGISTERS
from pylxpweb.registers.inverter_holding import INVERTER_HOLDING_REGISTERS
from pylxpweb.registers.inverter_input import INVERTER_INPUT_REGISTERS

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "registers"
INVERTER = ("EG4_HYBRID", "EG4_OFFGRID", "LXP")
FAMILIES = (*INVERTER, "GRIDBOSS")
GRADES = (
    "firmware-confirmed",
    "live-observed",
    "vendor-documented",
    "community-only",
    "inferred",
    "unknown",
)
# The keeper's grades, never mapped upwards. ``portal-correlated`` is a cloud
# and local value that agree without a recorded change, which is short of this
# map's live-observed grade; ``keeper_grade`` keeps the original word.
KEEPER_GRADES = {
    "firmware-proven": "firmware-confirmed",
    "hardware-toggle-proven": "live-observed",
    "portal-correlated": "inferred",
    "lineage-inferred": "inferred",
    "inferred": "inferred",
    "asserted-unverified": "unknown",
}
DUMP_FAMILY = {"GridBoss": "GRIDBOSS", "LXP": "LXP", "SNA": "EG4_OFFGRID"}

type Claim = dict[str, Any]
type Key = tuple[str, str, int]


def keeper_families(row: dict[str, Any]) -> tuple[str, ...]:
    """The families a keeper row's free-text scope covers; the fewest it can mean."""
    if row["device"] == "gridboss":
        return ("GRIDBOSS",)
    scope = row["scope"].lower()
    if "ceaa" in scope or "ccaa" in scope or scope.startswith(("one 12000xp", "6000xp/off-grid")):
        return ("EG4_OFFGRID",)
    if "off-grid and hybrid" in scope or "hybrid and off-grid" in scope or "plus off-grid" in scope:
        return ("EG4_HYBRID", "EG4_OFFGRID")
    if "hybrid/lxp" in scope:
        return ("EG4_HYBRID", "LXP")
    if "lxp-lb-us" in scope and "flexboss" not in scope or "lxp three-phase" in scope:
        return ("LXP",)
    if any(word in scope for word in ("off-grid image", "12000xp", "eg4_offgrid", "decoded cc")):
        return ("EG4_OFFGRID",)
    if any(word in scope for word in ("hybrid", "18kpv", "flexboss", "split-phase images")):
        return ("EG4_HYBRID",)
    return INVERTER


def collect() -> dict[Key, list[Claim]]:
    """Every claim, keyed by (device, space, address)."""
    claims: dict[Key, list[Claim]] = defaultdict(list)

    for path in sorted((DOCS / "evidence").glob("vendor-*.json")):
        document = json.loads(path.read_text())
        for fact in document["facts"]:
            claims["inverter", fact["space"], fact["address"]].append(
                {
                    "families": document["families"],
                    "name": fact["name"],
                    **{k: fact[k] for k in ("bits", "unit", "range") if k in fact},
                    "grade": "vendor-documented",
                    "source": f"{document['id']} p.{fact['page']}",
                }
            )

    dumps = read_dumps()
    shared = {
        (address, name)
        for family, _, blocks in dumps
        if family != "GRIDBOSS"
        for address, _, names in blocks
        for name in names
    }
    portal: dict[tuple[str, int, int, tuple[str, ...]], set[str]] = defaultdict(set)
    for family, model, blocks in dumps:
        for address, words, names in blocks:
            portal[family, address, words, names].add(model)
    for (family, address, words, names), models in sorted(portal.items()):
        device = "gridboss" if family == "GRIDBOSS" else "inverter"
        for name in names or (None,):
            # The portal labels every device from one shared name table, so a
            # name it also gives another device class says little about this one.
            overlay = name is not None and (
                (family == "GRIDBOSS" and (address, name) in shared)
                or ("LSP" in name)
                or ("MIDBOX" in name and family != "GRIDBOSS")
            )
            claim: Claim = {
                "families": [family],
                "name": name,
                "grade": "unknown"
                if name is None
                else "inferred"
                if overlay
                else "vendor-documented",
                "source": "portal parameter read",
                "scope": ", ".join(sorted(models)),
            }
            if words > 1:
                claim["words"] = words
            if overlay:
                claim["note"] = "Shared portal label; not shown to apply to this device."
            if name is None:
                claim["note"] = "The portal read returned no parameter for this register."
            claims[device, "holding", address].append(claim)

    keeper = json.loads((DOCS / "evidence" / "keeper.json").read_text())
    for row in keeper["rows"]:
        grade = KEEPER_GRADES.get(row["keeper_grade"])
        if grade is None:
            continue
        for address in row["addresses"]:
            claims[row["device"], row["space"], address].append(
                {
                    "families": list(keeper_families(row)),
                    "name": row["claim"],
                    **({"bits": row["bits"]} if row["bits"] else {}),
                    "grade": grade,
                    "keeper_grade": row["keeper_grade"],
                    "source": f"llmwiki register keeper L{row['line']}",
                    "scope": row["scope"],
                }
            )

    for path in sorted((DOCS / "evidence").glob("*.json")):
        if path.name == "curated.json" or path.name.startswith(("live-", "community-")):
            for claim in json.loads(path.read_text())["claims"]:
                claim = dict(claim)
                key = (claim.pop("device"), claim.pop("space"), claim.pop("address"))
                claims[key].append(claim)

    for definition in INVERTER_INPUT_REGISTERS:
        claims["inverter", "input", definition.address].append(code_claim(definition))
    for holding in INVERTER_HOLDING_REGISTERS:
        claims["inverter", "holding", holding.address].append(code_claim(holding))
    for gridboss in GRIDBOSS_REGISTERS:
        claims["gridboss", "input", gridboss.address].append(
            code_claim(gridboss, ["GRIDBOSS"], "community-only")
        )
    mark_disputes(claims)
    return claims


def mark_disputes(claims: dict[Key, list[Claim]]) -> None:
    """Mark every claim that disputes.json contradicts; each entry must match one."""
    for dispute in json.loads((DOCS / "evidence" / "disputes.json").read_text())["disputes"]:
        key = (dispute["device"], dispute["space"], dispute["address"])
        hits = 0
        for claim in list(claims[key]):
            shared = set(claim["families"]) & set(dispute["families"])
            if (
                not shared
                or not claim["source"].startswith(dispute["source"])
                or ("unit" in dispute and claim.get("unit") != dispute["unit"])
            ):
                continue
            hits += 1
            reason = {"disputed": f"{dispute['reason']} ({dispute['evidence']})"}
            # Only the families the evidence covers are disputed; split the rest off.
            if rest := sorted(set(claim["families"]) - shared):
                claims[key].append({**claim, "families": rest})
            claim.update(families=sorted(shared), **reason)
        if not hits:
            raise ValueError(f"dispute matches no claim: {dispute}")


def code_claim(
    definition: Any, families: list[str] | None = None, grade: str = "inferred"
) -> Claim:
    """What pylxpweb's own definition says, which is not evidence of its own."""
    claim: Claim = {
        "families": families or sorted(definition.models),
        "name": definition.canonical_name,
        "grade": grade,
        "source": "pylxpweb register definition",
    }
    scale = int(getattr(definition, "scale", 1))
    if definition.unit or scale != 1:
        claim["unit"] = f"{'' if scale == 1 else f'{1 / scale:g}'}{definition.unit}"
    if getattr(definition, "signed", False):
        claim["signed"] = True
    if definition.bit_width == 32:
        claim["words"] = 2
    position = getattr(definition, "bit_position", None)
    if position is not None:
        claim["bits"] = [position, position + definition.field_width - 1]
    if getattr(definition, "packed", None):
        claim["note"] = f"packed: {definition.packed}"
    return claim


def read_dumps() -> list[tuple[str, str, list[tuple[int, int, tuple[str, ...]]]]]:
    """(family, model and firmware, [(address, words, names)]) per portal dump."""
    dumps = []
    for path in sorted((ROOT / "docs" / "inverters").glob("*.md")):
        if path.name == "README.md":
            continue
        text = path.read_text()
        family = next((f for p, f in DUMP_FAMILY.items() if path.name.startswith(p)), "EG4_HYBRID")
        firmware = re.search(r'`HOLD_FW_CODE`[^|]*\| "([^"]+)"', text)
        blocks = []
        for row in re.finditer(r"^\| [\d-]+ \| (\d+) \| (\d+) \| (.*?) \|", text, re.M):
            names = tuple(re.findall(r"`((?:HOLD|FUNC|BIT|MIDBOX|INPUT|OFF_GRID)_\w+)`", row[3]))
            address, words = int(row[1]), int(row[2])
            if names:
                blocks.append((address, words, names))
            else:
                blocks += [(address + i, 1, ()) for i in range(words)]
        model = path.name.split("_")[0]
        dumps.append((family, f"{model} {firmware[1]}" if firmware else model, blocks))
    return dumps


def best(claims: list[Claim]) -> str:
    return min((c["grade"] for c in claims), key=GRADES.index, default="unknown")


def build() -> dict[str, Any]:
    registers = []
    for (device, space, address), claims in sorted(collect().items()):
        families = {}
        for family in FAMILIES:
            mine = [c for c in claims if family in c["families"]]
            if not mine:
                continue
            named = [c for c in mine if c.get("name") and "disputed" not in c]
            encoded = [c for c in named if "unit" in c or "bits" in c or "range" in c]
            encoded += [c for c in named if c["source"].startswith("llmwiki")]
            top = min(named, key=lambda c: GRADES.index(c["grade"]), default=None)
            families[family] = {
                "name": top["name"] if top else None,
                "identity_grade": best(named),
                "encoding_grade": best(encoded),
                "live": live_check(mine),
            }
        registers.append(
            {
                "device": device,
                "space": space,
                "address": address,
                "access": "read-only" if space == "input" else "unverified",
                "families": families,
                "claims": claims,
            }
        )
    return {
        "schema_version": 1,
        "grades": list(GRADES),
        "coverage": coverage(registers),
        "registers": registers,
    }


def live_check(claims: list[Claim]) -> str | None:
    """Whether a live cloud and local value agreed, short of a recorded change."""
    seen = {c["live"] for c in claims if "live" in c}
    return next((word for word in ("confirmed", "correlated") if word in seen), None)


def coverage(registers: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, int]]]:
    """Registers per family and space, counted by identity and encoding grade."""
    result: dict[str, dict[str, dict[str, int]]] = {}
    for family in FAMILIES:
        for space in ("holding", "input"):
            rows = [
                r["families"][family]
                for r in registers
                if r["space"] == space and family in r["families"]
            ]
            counts = {
                kind: Counter(row[f"{kind}_grade"] for row in rows)
                for kind in ("identity", "encoding")
            }
            result[f"{family}/{space}"] = {
                kind: {grade: counts[kind][grade] for grade in GRADES} for kind in counts
            }
    return result


def cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render(data: dict[str, Any]) -> str:
    lines = [
        "# Register map",
        "",
        "Generated by `scripts/build_register_map.py`; do not edit. "
        "See [README.md](README.md) for grades, sources and open questions. "
        "The full claims and their sources are in [register-map.json](register-map.json).",
        "",
        "## Coverage",
        "",
        "Registers per family, by the best grade for what the register is (identity) "
        "and for its unit, range or bits (encoding).",
        "",
        "| Family | Space | Grade of | " + " | ".join(GRADES) + " | Total |",
        "|---|---|---|" + "---:|" * (len(GRADES) + 1),
    ]
    for key, kinds in data["coverage"].items():
        family, space = key.split("/")
        for kind, counts in kinds.items():
            lines.append(
                f"| {family} | {space} | {kind} | "
                + " | ".join(str(n) for n in counts.values())
                + f" | {sum(counts.values())} |"
            )
    for device, space, title in (
        ("inverter", "holding", "Inverter holding registers"),
        ("inverter", "input", "Inverter input registers"),
        ("gridboss", "holding", "GridBOSS holding registers"),
        ("gridboss", "input", "GridBOSS input registers"),
    ):
        lines += [
            "",
            f"## {title}",
            "",
            "| Register | Field | Unit | Range | Families: grade | Sources |",
        ]
        lines.append("|---:|---|---|---|---|---|")
        for register in data["registers"]:
            if (register["device"], register["space"]) == (device, space):
                lines += render_register(register)
    return "\n".join(lines) + "\n"


def render_register(register: dict[str, Any]) -> list[str]:
    """One row per distinct field, strongest grade first; unnamed registers once."""
    fields: dict[tuple[Any, ...], list[Claim]] = defaultdict(list)
    for claim in register["claims"]:
        if claim.get("name"):
            key = (tuple(claim.get("bits", ())), claim["name"], claim.get("disputed", ""))
            fields[key].append(claim)
    if not fields:
        families = ", ".join(register["families"])
        return [f"| {register['address']} | (no name known) | | | {families}: unknown | |"]
    rows = []
    order = sorted(
        fields.items(), key=lambda f: (f[0][0] or (-1,), GRADES.index(best(f[1])), f[0][1])
    )
    for (bits, name, disputed), claims in order:
        label = (
            f"b{bits[0]}"
            if bits and bits[0] == bits[1]
            else f"b{bits[0]}-{bits[1]}"
            if bits
            else ""
        )
        grades: dict[str, str] = {}
        for family in FAMILIES:
            mine = [c for c in claims if family in c["families"]]
            if mine:
                grades[family] = best(mine)
        rows.append(
            f"| {register['address']} | {cell(f'{label} {name}'.strip())} "
            f"| {cell(next((c['unit'] for c in claims if 'unit' in c), ''))} "
            f"| {cell(next((c['range'] for c in claims if 'range' in c), ''))} "
            f"| {', '.join(f'{f}: {g}' for f, g in grades.items())}"
            f"{f'<br>live check: {live}' if (live := live_check(claims)) else ''}"
            f"{f'<br>**disputed:** {cell(disputed)}' if disputed else ''} "
            f"| {cell('; '.join(dict.fromkeys(c['source'] for c in claims)))} |"
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the files are out of date")
    args = parser.parse_args()
    data = build()
    outputs = {
        DOCS / "register-map.json": json.dumps(data, indent=1, ensure_ascii=False) + "\n",
        DOCS / "REGISTER_MAP.md": render(data),
    }
    stale = [p.name for p, text in outputs.items() if not p.exists() or p.read_text() != text]
    if args.check:
        if stale:
            print("Out of date, rerun scripts/build_register_map.py:", ", ".join(stale))
        return bool(stale)
    for path, text in outputs.items():
        path.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
