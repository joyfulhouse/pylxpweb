"""Offline-first Versions & Device Catalog resolver with optional GitHub ETag refresh.

Security boundary:
- Remote catalog refreshes update display metadata, release notes, and firmware
  availability ONLY. They MUST NEVER alter executable register write policies,
  codecs, or safety allowlists (those live in code-reviewed ``pylxpweb.schema``).
- Unknown devices or firmware channels always resolve to ``state="unknown"``
  (never falsely reporting ``state="current"`` / "Up to date").
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from typing import Any, Literal
from urllib.parse import urlparse

import aiohttp

_LOGGER = logging.getLogger(__name__)

_DEFAULT_CATALOG_BASE_URL = (
    "https://raw.githubusercontent.com/joyfulhouse/pylxpweb/main/src/pylxpweb/catalog"
)
_MAX_CATALOG_BYTES = 1_048_576  # 1 MiB safety cap on remote catalog JSON payloads
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_FW_STRING_RE = re.compile(r"^([A-Za-z]{4})-([0-9A-Fa-f]{4,6})$")


@dataclass(frozen=True, slots=True)
class CatalogDevice:
    """Device identity record from ``devices.json``."""

    id: str
    kind: Literal["inverter", "mid", "battery"]
    brand: str
    model: str
    aliases: tuple[str, ...]
    family: str | None
    grid_type: str
    pv_string_count: int
    type_codes: frozenset[int]
    fw_prefixes: frozenset[str]
    power_ratings: frozenset[int] = field(default_factory=frozenset)
    h0_values: frozenset[int] = field(default_factory=frozenset)
    h1_values: frozenset[int] = field(default_factory=frozenset)
    firmware_channel: str | None = None
    notes: str = ""

    def matches(
        self,
        *,
        type_code: int | None,
        fw_prefix: str | None,
        power_rating: int | None = None,
        h0: int | None = None,
        h1: int | None = None,
    ) -> tuple[bool, int]:
        """Return ``(matched, specificity)`` for this device record."""
        if self.type_codes and (type_code is None or type_code not in self.type_codes):
            return False, 0
        if self.fw_prefixes and (not fw_prefix or fw_prefix.upper() not in self.fw_prefixes):
            return False, 0
        if self.power_ratings and (power_rating is None or power_rating not in self.power_ratings):
            return False, 0
        if self.h0_values and (h0 is None or h0 not in self.h0_values):
            return False, 0
        if self.h1_values and (h1 is None or h1 not in self.h1_values):
            return False, 0
        specificity = (
            (10 if self.type_codes else 0)
            + (20 if self.fw_prefixes else 0)
            + (40 if self.power_ratings else 0)
            + (80 if self.h0_values or self.h1_values else 0)
        )
        return True, specificity


@dataclass(frozen=True, slots=True)
class FirmwareRelease:
    """Firmware release entry from ``firmware_releases.json``."""

    channel_id: str
    version: str
    components: dict[str, int]
    released: str | None
    availability: frozenset[str]
    encrypted: str = "unknown"
    summary: str = ""
    source_url: str | None = None
    file_sha256s: tuple[str, ...] = ()

    @property
    def is_offered(self) -> bool:
        return "offered" in self.availability and "withdrawn" not in self.availability


@dataclass(frozen=True, slots=True)
class FirmwareCheckResult:
    """Result of comparing an installed firmware version against the catalog."""

    state: Literal["update", "current", "unknown"]
    installed_version: str | None
    latest_version: str | None = None
    release: FirmwareRelease | None = None
    reason: str = ""


def _parse_installed_components(
    firmware_version: str | None,
    channel_components: list[dict[str, Any]],
) -> dict[str, int] | None:
    """Parse a firmware code string like ``FAAB-2525`` or ``ccaa-1E1515`` into component ints."""
    if not firmware_version:
        return None
    match = _FW_STRING_RE.match(firmware_version.strip())
    if not match:
        return None
    hex_part = match.group(2)
    expected_len = len(channel_components) * 2
    if len(hex_part) != expected_len:
        # Handle 4-digit string for 3-component channel only if third byte omitted -> unknown
        return None
    parsed: dict[str, int] = {}
    for idx, comp in enumerate(channel_components):
        chunk = hex_part[idx * 2 : idx * 2 + 2]
        parsed[str(comp["name"])] = int(chunk, 16)
    return parsed


class DeviceCatalog:
    """Immutable snapshot of the Versions & Device Catalog."""

    def __init__(
        self,
        devices_payload: dict[str, Any],
        firmware_payload: dict[str, Any],
    ) -> None:
        self.catalog_version: str = str(
            firmware_payload.get("catalog_version")
            or devices_payload.get("catalog_version")
            or "0.0.0"
        )
        self._devices: tuple[CatalogDevice, ...] = self._load_devices(devices_payload)
        self._channels: dict[str, dict[str, Any]] = {}
        self._releases: dict[str, tuple[FirmwareRelease, ...]] = {}
        self._load_firmware(firmware_payload)

    @staticmethod
    def _load_devices(payload: dict[str, Any]) -> tuple[CatalogDevice, ...]:
        devices: list[CatalogDevice] = []
        for entry in payload.get("devices", ()):
            match_cfg = entry.get("match", {})
            devices.append(
                CatalogDevice(
                    id=str(entry["id"]),
                    kind=entry["kind"],
                    brand=str(entry.get("brand", "")),
                    model=str(entry["model"]),
                    aliases=tuple(str(a) for a in entry.get("aliases", ())),
                    family=entry.get("family"),
                    grid_type=str(entry.get("grid_type", "unknown")),
                    pv_string_count=int(entry.get("pv_string_count", 0)),
                    type_codes=frozenset(int(x) for x in match_cfg.get("type_codes", ())),
                    fw_prefixes=frozenset(str(p).upper() for p in match_cfg.get("fw_prefixes", ())),
                    power_ratings=frozenset(int(x) for x in match_cfg.get("power_ratings", ())),
                    h0_values=frozenset(int(x) for x in match_cfg.get("h0", ())),
                    h1_values=frozenset(int(x) for x in match_cfg.get("h1", ())),
                    firmware_channel=entry.get("firmware_channel"),
                    notes=str(entry.get("notes", "")),
                )
            )
        return tuple(devices)

    def _load_firmware(self, payload: dict[str, Any]) -> None:
        for ch in payload.get("channels", ()):
            ch_id = str(ch["id"]).lower()
            self._channels[ch_id] = ch
            rels: list[FirmwareRelease] = []
            for rel in ch.get("releases", ()):
                notes = rel.get("notes") or {}
                files = rel.get("files") or ()
                rels.append(
                    FirmwareRelease(
                        channel_id=ch_id,
                        version=str(rel["version"]),
                        components={
                            str(k): int(str(v), 16)
                            for k, v in (rel.get("components") or {}).items()
                        },
                        released=rel.get("released"),
                        availability=frozenset(str(a) for a in rel.get("availability", ())),
                        encrypted=str(rel.get("encrypted", "unknown")),
                        summary=str(notes.get("summary", "")),
                        source_url=notes.get("source_url"),
                        file_sha256s=tuple(
                            str(f["sha256"])
                            for f in files
                            if isinstance(f, dict) and f.get("sha256")
                        ),
                    )
                )
            self._releases[ch_id] = tuple(rels)

    @staticmethod
    @lru_cache(maxsize=1)
    def _bundled_payloads() -> tuple[dict[str, Any], dict[str, Any]]:
        """Load and cache bundled JSON payloads from the installed wheel."""
        pkg = resources.files("pylxpweb.catalog")
        devices_payload = json.loads((pkg / "devices.json").read_text(encoding="utf-8"))
        firmware_payload = json.loads((pkg / "firmware_releases.json").read_text(encoding="utf-8"))
        return devices_payload, firmware_payload

    @classmethod
    @lru_cache(maxsize=1)
    def bundled(cls) -> DeviceCatalog:
        """Load and memoize the catalog bundled inside the installed ``pylxpweb`` wheel."""
        devices_payload, firmware_payload = cls._bundled_payloads()
        return cls(devices_payload, firmware_payload)

    @property
    def devices(self) -> tuple[CatalogDevice, ...]:
        return self._devices

    @property
    def channels(self) -> tuple[str, ...]:
        """Known firmware channel IDs in the loaded catalog."""
        return tuple(self._channels)

    def get_device_by_id(self, device_id: str) -> CatalogDevice | None:
        for device in self._devices:
            if device.id == device_id:
                return device
        return None

    def resolve_device(
        self,
        *,
        type_code: int | None,
        firmware_version: str | None = None,
        power_rating: int | None = None,
        h0: int | None = None,
        h1: int | None = None,
    ) -> CatalogDevice | None:
        """Resolve the single best-matching ``CatalogDevice``, or ``None`` if unknown/ambiguous."""
        fw_prefix = (
            firmware_version.strip()[:4].upper()
            if firmware_version and len(firmware_version.strip()) >= 4
            else None
        )
        matches: list[tuple[int, CatalogDevice]] = []
        for device in self._devices:
            ok, spec = device.matches(
                type_code=type_code,
                fw_prefix=fw_prefix,
                power_rating=power_rating,
                h0=h0,
                h1=h1,
            )
            if ok:
                matches.append((spec, device))
        if not matches:
            return None
        matches.sort(key=lambda item: item[0], reverse=True)
        top_spec = matches[0][0]
        top_matches = [dev for spec, dev in matches if spec == top_spec]
        if len(top_matches) != 1:
            return None
        return top_matches[0]

    def check_firmware_update(
        self,
        *,
        firmware_version: str | None,
        type_code: int | None = None,
        channel_id: str | None = None,
        holding_words: dict[int, int] | None = None,
    ) -> FirmwareCheckResult:
        """Check whether an offered firmware update exists in the catalog.

        Returns ``state="unknown"`` whenever the channel, installed version, or
        offered release cannot be established with certainty — never falsely
        claiming ``state="current"``.
        """
        resolved_channel = channel_id.lower() if channel_id else None
        if resolved_channel is None and firmware_version:
            prefix = firmware_version.strip()[:4].upper()
            for cid, ch in self._channels.items():
                prefixes = {str(p).upper() for p in ch.get("prefixes", ())}
                if prefix in prefixes:
                    resolved_channel = cid
                    break
        if resolved_channel is None and type_code is not None:
            dev = self.resolve_device(type_code=type_code, firmware_version=firmware_version)
            if dev and dev.firmware_channel:
                resolved_channel = dev.firmware_channel.lower()

        if not resolved_channel or resolved_channel not in self._channels:
            return FirmwareCheckResult(
                state="unknown",
                installed_version=firmware_version,
                reason="Unknown firmware channel",
            )

        ch_meta = self._channels[resolved_channel]
        comp_defs = list(ch_meta.get("components", ()))
        installed: dict[str, int] | None = None

        if (
            holding_words is not None
            and comp_defs
            and all(int(c["holding"]) in holding_words for c in comp_defs)
        ):
            installed = {}
            for c in comp_defs:
                word = holding_words[int(c["holding"])]
                installed[str(c["name"])] = (
                    (word >> 8) & 0xFF if c["byte"] == "high" else word & 0xFF
                )
        if installed is None:
            installed = _parse_installed_components(firmware_version, comp_defs)

        if installed is None:
            return FirmwareCheckResult(
                state="unknown",
                installed_version=firmware_version,
                reason="Cannot parse installed firmware components",
            )

        offered = [
            rel
            for rel in self._releases.get(resolved_channel, ())
            if rel.is_offered and set(rel.components) == set(installed)
        ]
        if not offered:
            return FirmwareCheckResult(
                state="unknown",
                installed_version=firmware_version,
                reason=f"No offered releases recorded for channel '{resolved_channel}'",
            )

        best: FirmwareRelease | None = None
        for rel in offered:
            if best is None or all(rel.components[k] >= best.components[k] for k in rel.components):
                best = rel

        if best is None:
            return FirmwareCheckResult(
                state="unknown",
                installed_version=firmware_version,
                reason="Unable to rank offered releases",
            )

        if best.components == installed:
            return FirmwareCheckResult(
                state="current",
                installed_version=firmware_version,
                latest_version=best.version,
                release=best,
                reason="Installed firmware matches latest offered catalog release",
            )

        if all(best.components[k] >= installed[k] for k in best.components):
            return FirmwareCheckResult(
                state="update",
                installed_version=firmware_version,
                latest_version=best.version,
                release=best,
                reason=f"Catalog lists newer offered release {best.version}",
            )

        return FirmwareCheckResult(
            state="unknown",
            installed_version=firmware_version,
            latest_version=best.version,
            release=best,
            reason="Installed version is newer than or divergent from catalog",
        )


def _validate_catalog_base_url(base_url: str) -> str:
    """Ensure remote catalog URLs use HTTPS (allowing HTTP only on loopback for tests)."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme == "https" and parsed.netloc:
        return cleaned
    if parsed.scheme == "http" and (parsed.hostname or "").lower() in _LOCAL_HTTP_HOSTS:
        return cleaned
    raise ValueError(
        f"Catalog base_url must use https:// (or loopback http:// for tests), got {base_url!r}"
    )


class CatalogClient:
    """Offline-first catalog loader with optional ETag-cached GitHub JSON refresh."""

    def __init__(
        self,
        *,
        session: aiohttp.ClientSession | None = None,
        base_url: str = _DEFAULT_CATALOG_BASE_URL,
        timeout_seconds: float = 15.0,
        max_bytes: int = _MAX_CATALOG_BYTES,
    ) -> None:
        self._session = session
        self._base_url = _validate_catalog_base_url(base_url)
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._max_bytes = max_bytes
        bundled_devices, bundled_fw = DeviceCatalog._bundled_payloads()
        self._catalog = DeviceCatalog.bundled()
        self._etags: dict[str, str] = {}
        # Seed raw cache from bundled payloads so single-file 200 + 304 updates work.
        self._raw_cache: dict[str, dict[str, Any]] = {
            "devices.json": bundled_devices,
            "firmware_releases.json": bundled_fw,
        }

    @property
    def catalog(self) -> DeviceCatalog:
        return self._catalog

    async def refresh(self) -> bool:
        """Fetch updated catalog JSONs from GitHub using ETag conditional GET.

        Returns ``True`` if the catalog was updated, ``False`` on 304 Not Modified
        or when offline / no session is provided. Never raises on transient errors.
        """
        if self._session is None:
            return False

        updated = False
        pending_cache = dict(self._raw_cache)
        for filename in ("devices.json", "firmware_releases.json"):
            url = f"{self._base_url}/{filename}"
            headers: dict[str, str] = {}
            if filename in self._etags:
                headers["If-None-Match"] = self._etags[filename]
            try:
                async with self._session.get(url, headers=headers, timeout=self._timeout) as resp:
                    if resp.status == 304:
                        continue
                    if resp.status != 200:
                        _LOGGER.debug("Catalog fetch %s returned HTTP %s", url, resp.status)
                        return False
                    raw_bytes = await resp.content.read(self._max_bytes + 1)
                    if len(raw_bytes) > self._max_bytes:
                        _LOGGER.warning(
                            "Ignoring oversized catalog payload from %s (> %d bytes)",
                            url,
                            self._max_bytes,
                        )
                        return False
                    payload = json.loads(raw_bytes.decode("utf-8"))
                    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
                        _LOGGER.warning("Ignoring invalid catalog payload from %s", url)
                        return False
                    etag = resp.headers.get("ETag")
                    if etag:
                        self._etags[filename] = etag
                    pending_cache[filename] = payload
                    updated = True
            except (aiohttp.ClientError, TimeoutError, UnicodeDecodeError, ValueError) as err:
                _LOGGER.debug("Catalog refresh failed for %s: %s", url, err)
                return False

        if updated:
            try:
                new_catalog = DeviceCatalog(
                    pending_cache["devices.json"],
                    pending_cache["firmware_releases.json"],
                )
            except (KeyError, TypeError, ValueError) as err:
                _LOGGER.warning("Refusing malformed remote catalog update: %s", err)
                return False
            self._raw_cache = pending_cache
            self._catalog = new_catalog
            return True
        return False
