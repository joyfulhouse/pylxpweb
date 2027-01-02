"""Unit tests for holding-register read coalescing & safe FC06/FC16 write planning."""

from __future__ import annotations

import pytest

from pylxpweb.transports._batch import (
    FC06_ONLY_SCHEDULE_REGISTERS,
    coalesce_holding_ranges,
    coalesce_register_addresses,
    plan_holding_writes,
)


class TestCoalesceHoldingRanges:
    def test_merges_adjacent_and_intra_block_gaps_without_crossing_40_boundary(self) -> None:
        # Typical hybrid parameter ranges: 100..125, 152..161, 202..233
        ranges = [
            (100, 4),
            (105, 2),
            (110, 1),
            (116, 2),
            (125, 1),
            (152, 6),
            (158, 4),
            (202, 1),
            (206, 7),
            (218, 2),
            (227, 2),
            (232, 1),
            (233, 1),
        ]
        blocks = coalesce_holding_ranges(
            ranges, max_block_size=40, max_gap=8, respect_block_boundary=True
        )
        # 100..117 (inside 80..119), 125 (120..159), 152..157+158..161 crosses 160!
        # Boundary-safe mode keeps 152..157 & 158..161 split while collapsing ALL SIX
        # reads in 202..233 (inside 200..239) into ONE 32-register FC03 read!
        spans = [(b.start, b.count) for b in blocks]
        assert spans == [(100, 18), (125, 1), (152, 6), (158, 4), (202, 32)]
        assert len(blocks) == 5  # 13 reads -> 5 reads (62% fewer bus round-trips!)

    def test_zero_gap_merges_strictly_contiguous_only(self) -> None:
        blocks = coalesce_holding_ranges(
            [(100, 4), (105, 2), (232, 1), (233, 1)],
            max_gap=0,
            respect_block_boundary=True,
        )
        assert [(b.start, b.count) for b in blocks] == [(100, 4), (105, 2), (232, 2)]
        assert blocks[2].coalesced is True
        assert blocks[2].members == ((232, 1), (233, 1))

    def test_coalesce_register_addresses_for_targeted_readback(self) -> None:
        blocks = coalesce_register_addresses([160, 161, 158, 159, 68, 69])
        assert [(b.start, b.count) for b in blocks] == [(68, 2), (158, 2), (160, 2)]


class TestPlanHoldingWrites:
    def test_caps_contiguous_fc16_chunks_at_max_block(self) -> None:
        params = {addr: addr for addr in range(100, 190)}  # 90 contiguous regs
        groups = plan_holding_writes(params, max_fc16_block=40)
        assert [(start, len(vals)) for start, vals in groups] == [
            (100, 40),
            (140, 40),
            (180, 10),
        ]

    def test_splits_fc06_only_schedule_registers_into_single_writes(self) -> None:
        params = {66: 50, 67: 90, 68: 0, 69: 0, 70: 0}
        groups = plan_holding_writes(
            params,
            fc06_only_addresses=FC06_ONLY_SCHEDULE_REGISTERS,
        )
        assert groups == [
            (66, [50, 90]),  # safe FC16 contiguous batch
            (68, [0]),  # schedule FC06 single write
            (69, [0]),  # schedule FC06 single write
            (70, [0]),  # schedule FC06 single write
        ]

    def test_invalid_limits_raise(self) -> None:
        with pytest.raises(ValueError, match="max_block_size"):
            coalesce_holding_ranges([(0, 1)], max_block_size=0)
        with pytest.raises(ValueError, match="max_fc16_block"):
            plan_holding_writes({1: 2}, max_fc16_block=0)
