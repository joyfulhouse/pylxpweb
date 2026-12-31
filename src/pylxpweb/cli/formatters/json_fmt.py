"""JSON formatter for diagnostic output.

Generates structured JSON output with all collection data, metadata,
and comparison results.
"""

from __future__ import annotations

import json
from datetime import datetime

from pylxpweb import __version__
from pylxpweb.cli.collectors.base import CollectionResult, ComparisonResult
from pylxpweb.cli.utils.sanitize import (
    sanitize_register_value,
    sanitize_registers,
    sanitize_serial,
    sanitize_text,
    sanitize_username,
)

from .base import DiagnosticData


class JSONFormatter:
    """Format diagnostic data as JSON.

    Produces a structured JSON document containing:
    - Metadata (tool version, timestamp, options)
    - Collections (register data from each source)
    - Comparison (mismatches between sources)
    - Statistics (register counts, durations)

    Example output:
        {
            "metadata": {
                "tool_version": "0.5.23",
                "timestamp": "2026-01-25T14:30:22-08:00",
                ...
            },
            "collections": [
                {
                    "source": "modbus",
                    "serial_number": "CE12345678",
                    "input_registers": {"0": 1234, ...},
                    "holding_registers": {"0": 5678, ...}
                }
            ],
            "comparison": { ... },
            "statistics": { ... }
        }
    """

    def __init__(
        self,
        indent: int = 2,
        sanitize: bool = True,
    ) -> None:
        """Initialize JSON formatter.

        Args:
            indent: JSON indentation level
            sanitize: Whether to mask sensitive data
        """
        self._indent = indent
        self._sanitize = sanitize

    @property
    def file_extension(self) -> str:
        """Return file extension."""
        return "json"

    @property
    def is_binary(self) -> bool:
        """Return False - JSON is text."""
        return False

    def format(self, data: DiagnosticData) -> str:
        """Generate JSON output.

        Args:
            data: Diagnostic data to format

        Returns:
            JSON string
        """
        output = {
            "metadata": self._format_metadata(data),
            "collections": [self._format_collection(c) for c in data.collections],
            "comparison": self._format_comparison(data.comparison) if data.comparison else None,
            "statistics": self._format_statistics(data),
        }

        return json.dumps(output, indent=self._indent, default=self._json_serializer)

    def _format_metadata(self, data: DiagnosticData) -> dict[str, str | int | bool | None]:
        """Format metadata section."""
        return {
            "tool_version": __version__,
            "timestamp": data.timestamp.isoformat(),
            "serial_number": self._sanitize_serial(data.serial_number),
            "firmware_version": data.firmware_version,
            "sanitized": self._sanitize,
            **{
                key: self._sanitize_text(value, data.serial_number)
                if isinstance(value, str)
                else value
                for key, value in data.metadata.items()
            },
        }

    def _format_collection(self, collection: CollectionResult) -> dict[str, object]:
        """Format a single collection result."""
        return {
            "source": collection.source,
            "timestamp": collection.timestamp.isoformat(),
            "serial_number": self._sanitize_serial(collection.serial_number),
            "firmware_version": collection.firmware_version,
            "inverter_family": (
                collection.inverter_family.value if collection.inverter_family else None
            ),
            "connection_params": self._sanitize_params(collection.connection_params),
            "input_registers": {
                str(addr): val
                for addr, val in sorted(
                    sanitize_registers(
                        collection.input_registers, "input", enabled=self._sanitize
                    ).items()
                )
            },
            "holding_registers": {
                str(addr): val
                for addr, val in sorted(
                    sanitize_registers(
                        collection.holding_registers, "holding", enabled=self._sanitize
                    ).items()
                )
            },
            "errors": [
                self._sanitize_text(error, *collection.known_serials())
                for error in collection.errors
            ],
            "duration_seconds": round(collection.duration_seconds, 2),
            "statistics": {
                "input_count": collection.input_register_count(),
                "input_nonzero": collection.input_nonzero_count(),
                "holding_count": collection.holding_register_count(),
                "holding_nonzero": collection.holding_nonzero_count(),
            },
        }

    def _format_comparison(self, comparison: ComparisonResult) -> dict[str, object]:
        """Format comparison result."""
        return {
            "sources": comparison.sources,
            "timestamp": comparison.timestamp.isoformat(),
            "is_match": comparison.is_match(),
            "input_mismatches": [
                {
                    "address": m.address,
                    "source_a": m.source_a,
                    "value_a": (
                        sanitize_register_value(
                            m.address, m.value_a, "input", enabled=self._sanitize
                        )
                        if m.value_a is not None
                        else None
                    ),
                    "source_b": m.source_b,
                    "value_b": (
                        sanitize_register_value(
                            m.address, m.value_b, "input", enabled=self._sanitize
                        )
                        if m.value_b is not None
                        else None
                    ),
                }
                for m in comparison.input_mismatches
            ],
            "holding_mismatches": [
                {
                    "address": m.address,
                    "source_a": m.source_a,
                    "value_a": (
                        sanitize_register_value(
                            m.address, m.value_a, "holding", enabled=self._sanitize
                        )
                        if m.value_a is not None
                        else None
                    ),
                    "source_b": m.source_b,
                    "value_b": (
                        sanitize_register_value(
                            m.address, m.value_b, "holding", enabled=self._sanitize
                        )
                        if m.value_b is not None
                        else None
                    ),
                }
                for m in comparison.holding_mismatches
            ],
            "statistics": {
                "input_match_count": comparison.input_match_count,
                "holding_match_count": comparison.holding_match_count,
                "input_mismatch_count": len(comparison.input_mismatches),
                "holding_mismatch_count": len(comparison.holding_mismatches),
            },
        }

    def _format_statistics(self, data: DiagnosticData) -> dict[str, int | float]:
        """Format statistics section."""
        total_duration = sum(c.duration_seconds for c in data.collections)
        return {
            "total_input_registers": data.total_input_registers(),
            "total_holding_registers": data.total_holding_registers(),
            "collection_count": len(data.collections),
            "total_duration_seconds": round(total_duration, 2),
        }

    def _sanitize_serial(self, serial: str) -> str:
        """Mask serial number if sanitization is enabled."""
        return sanitize_serial(serial, enabled=self._sanitize)

    def _sanitize_text(self, text: str, *serials: str) -> str:
        """Mask serial numbers inside free text if sanitization is enabled."""
        return sanitize_text(text, serials, enabled=self._sanitize)

    def _sanitize_params(self, params: dict[str, str | int]) -> dict[str, str | int]:
        """Sanitize connection parameters."""
        if not self._sanitize:
            return params

        result: dict[str, str | int] = {}
        for key, value in params.items():
            if key in ("password", "dongle_serial"):
                result[key] = "***"
            elif key == "username":
                result[key] = sanitize_username(str(value), enabled=self._sanitize)
            elif "serial" in key.lower():
                result[key] = self._sanitize_serial(str(value))
            elif isinstance(value, str):
                result[key] = self._sanitize_text(value)
            else:
                result[key] = value
        return result

    def _json_serializer(self, obj: object) -> str:
        """Custom JSON serializer for unsupported types."""
        if isinstance(obj, datetime):
            return obj.isoformat()
        raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")
