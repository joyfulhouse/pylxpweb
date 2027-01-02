"""Holding-register read coalescing and safe FC06/FC16 write planning.

Minimizes RS485 serial and WiFi dongle bus round-trips without crossing
firmware 40-register block boundaries or issuing FC16 multi-register writes
to schedule registers that only accept FC06 single-register writes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

DEFAULT_HOLDING_BLOCK_SIZE = 40
MAX_HOLDING_WRITE_BLOCK = 40

# Schedule packed-time registers reject FC16 multi-register writes on inverter
# firmware (eg4_web_monitor#277) and must be emitted as individual FC06 writes.
FC06_ONLY_SCHEDULE_REGISTERS: frozenset[int] = frozenset(
    {
        *range(68, 90),  # AC charge (68-73), forced charge (76-81), forced discharge (84-89)
        *range(152, 158),  # AC first (152-157)
        *range(209, 213),  # Peak shaving schedules (209-212)
        *range(256, 260),  # Generator charge schedules (256-259)
        *range(269, 275),  # Off-grid schedules (269-274)
    }
)


@dataclass(frozen=True, slots=True)
class HoldingReadBlock:
    """One planned FC03 holding-register transaction covering >= 1 member spans."""

    start: int
    count: int
    members: tuple[tuple[int, int], ...]

    @property
    def end(self) -> int:
        """Exclusive end address."""
        return self.start + self.count

    @property
    def coalesced(self) -> bool:
        """True when this block merges two or more requested spans."""
        return len(self.members) > 1


def coalesce_holding_ranges(
    ranges: Sequence[tuple[int, int]],
    *,
    max_block_size: int = DEFAULT_HOLDING_BLOCK_SIZE,
    max_gap: int = 0,
    respect_block_boundary: bool = True,
    block_boundary: int = DEFAULT_HOLDING_BLOCK_SIZE,
) -> list[HoldingReadBlock]:
    """Coalesce holding-register ``(start, count)`` spans into minimal FC03 reads.

    Args:
        ranges: Requested ``(start, count)`` register spans.
        max_block_size: Maximum registers per merged FC03 read (default 40).
        max_gap: Maximum unrequested gap registers that may be bridged inside
            the same block (default 0 = strictly contiguous/overlapping only).
        respect_block_boundary: When True (default), never merge spans that
            cross a ``block_boundary`` multiple (e.g. 0..39 vs 40..79), matching
            the vendor Modbus RTU 40-register block rule.
        block_boundary: Firmware block alignment boundary (default 40).

    Returns:
        Ordered list of :class:`HoldingReadBlock` transactions covering every
        requested address. Any single input span already exceeding
        ``max_block_size`` is preserved as-is so the caller's chunker handles it.
    """
    if max_block_size < 1:
        raise ValueError(f"max_block_size must be >= 1, got {max_block_size}")
    if max_gap < 0:
        raise ValueError(f"max_gap must be >= 0, got {max_gap}")

    valid = sorted(
        ((int(start), int(count)) for start, count in ranges if count > 0),
        key=lambda item: (item[0], item[0] + item[1]),
    )
    if not valid:
        return []

    merged: list[tuple[int, int, list[tuple[int, int]]]] = []
    for start, count in valid:
        end = start + count
        if merged:
            prev_start, prev_end, members = merged[-1]
            new_end = max(prev_end, end)
            gap = start - prev_end
            same_boundary = (
                not respect_block_boundary
                or block_boundary <= 0
                or (prev_start // block_boundary) == ((new_end - 1) // block_boundary)
            )
            if gap <= max_gap and (new_end - prev_start) <= max_block_size and same_boundary:
                members.append((start, count))
                merged[-1] = (prev_start, new_end, members)
                continue
        merged.append((start, end, [(start, count)]))

    return [
        HoldingReadBlock(start=start, count=end - start, members=tuple(members))
        for start, end, members in merged
    ]


def coalesce_register_addresses(
    addresses: Iterable[int],
    *,
    max_block_size: int = DEFAULT_HOLDING_BLOCK_SIZE,
    max_gap: int = 4,
    respect_block_boundary: bool = True,
) -> list[HoldingReadBlock]:
    """Convert arbitrary register addresses into minimal coalesced FC03 blocks."""
    unique_sorted = sorted({int(addr) for addr in addresses})
    return coalesce_holding_ranges(
        [(addr, 1) for addr in unique_sorted],
        max_block_size=max_block_size,
        max_gap=max_gap,
        respect_block_boundary=respect_block_boundary,
    )


def plan_holding_writes(
    parameters: Mapping[int, int],
    *,
    max_fc16_block: int = MAX_HOLDING_WRITE_BLOCK,
    fc06_only_addresses: frozenset[int] = frozenset(),
) -> list[tuple[int, list[int]]]:
    """Group holding-register writes into safe contiguous FC16/FC06 batches.

    Consecutive addresses are combined up to ``max_fc16_block`` registers per
    write, while any address in ``fc06_only_addresses`` is emitted as its own
    single-element batch so transports dispatch FC06 instead of FC16.
    """
    if max_fc16_block < 1:
        raise ValueError(f"max_fc16_block must be >= 1, got {max_fc16_block}")
    if not parameters:
        return []

    groups: list[tuple[int, list[int]]] = []
    current_start: int | None = None
    current_values: list[int] = []

    for address, value in sorted(parameters.items()):
        if address in fc06_only_addresses:
            if current_start is not None:
                groups.append((current_start, current_values))
                current_start = None
                current_values = []
            groups.append((address, [value]))
            continue

        if (
            current_start is not None
            and address == current_start + len(current_values)
            and len(current_values) < max_fc16_block
        ):
            current_values.append(value)
        else:
            if current_start is not None:
                groups.append((current_start, current_values))
            current_start = address
            current_values = [value]

    if current_start is not None and current_values:
        groups.append((current_start, current_values))

    return groups
