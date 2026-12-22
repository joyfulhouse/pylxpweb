"""Snapshot files: ``[section]`` lines, then ``key = value`` lines."""

from __future__ import annotations

from pathlib import Path

SNAPSHOTS = Path(__file__).parent / "snapshots"
Section = dict[str, str]


def write(name: str, header: list[str], sections: dict[str, Section]) -> None:
    lines = [f"# {line}" for line in header]
    for title, section in sections.items():
        lines += ["", f"[{title}]", *(f"{key} = {value}" for key, value in section.items())]
    SNAPSHOTS.mkdir(exist_ok=True)
    text = "\n".join(line.rstrip() for line in lines)
    (SNAPSHOTS / f"{name}.txt").write_text(text + "\n")


def read(name: str) -> dict[str, Section]:
    sections: dict[str, Section] = {}
    current: Section = {}
    for line in (SNAPSHOTS / f"{name}.txt").read_text().splitlines():
        if line.startswith("#") or not line:
            continue
        if line.startswith("[") and line.endswith("]") and " = " not in line:
            current = sections[line[1:-1]] = {}
            continue
        key, _, value = line.partition(" = ")
        current[key.removesuffix(" =")] = value
    return sections


def path_of(title: str) -> str:
    """The path that records a section of a device snapshot."""
    first, _, last = title.partition("/")
    if first == "limits":
        return "limits"
    return {"register set": "modbus", "HybridTransport": "hybrid"}.get(first, last)


def changes(
    name: str,
    recorded: dict[str, Section],
    *,
    path: str | None = None,
    additions_ok: bool = False,
) -> list[str]:
    """One line per value that moved: which device, which path, which value.

    A device test records only its own *path*, so only the sections of that path
    must be there. Without a path, all of them must.
    """
    expected = read(name)
    due = [title for title in expected if path is None or path_of(title) == path]
    found = [
        f"{name} [{title}]\n    was: {len(expected[title])} values\n    now: (section gone)"
        for title in due
        if title not in recorded
    ]
    for title, section in recorded.items():
        before = expected.get(title, {})
        for key in [*before, *(key for key in section if key not in before)]:
            old, new = before.get(key), section.get(key)
            new = None if new is None else new.rstrip()
            if old == new or (old is None and additions_ok):
                continue
            was = "(not in the snapshot)" if old is None else old
            now = "(gone)" if new is None else new
            found.append(f"{name} [{title}] {key}\n    was: {was}\n    now: {now}")
    return found


def report(found: list[str], limit: int = 40) -> str:
    more = f"\n... and {len(found) - limit} more" if len(found) > limit else ""
    return (
        f"{len(found)} recorded value(s) changed:\n"
        + "\n".join(found[:limit])
        + more
        + "\nIf this is intended, see tests/unit/regression/README.md."
    )
