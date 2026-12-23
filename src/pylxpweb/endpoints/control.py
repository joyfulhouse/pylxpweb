"""Device control endpoints for the Luxpower API.

This module provides device control functionality including:
- Parameter reading and writing
- Function enable/disable control
- Quick charge operations
"""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any, cast

from pylxpweb.constants import SCHEDULE_CONFIGS, ScheduleType
from pylxpweb.endpoints.base import BaseEndpoint
from pylxpweb.exceptions import LuxpowerAPIError, LuxpowerDeviceError
from pylxpweb.models import (
    ParameterReadResponse,
    QuickChargeStatus,
    SuccessResponse,
)

_LOGGER = logging.getLogger(__name__)

# Holding-register addresses occupied by the packed-time schedule families
# (each config spans 2 * periods registers from its base). These are writable
# only via the schedule setters (_set_schedule / write_time_parameter); a raw
# single-register cloud write of a packed value would not round-trip, so
# write_parameters rejects them. Derived once from SCHEDULE_CONFIGS.
_SCHEDULE_REGISTER_ADDRESSES: frozenset[int] = frozenset(
    address
    for config in SCHEDULE_CONFIGS.values()
    for address in range(config.base_register, config.base_register + 2 * config.periods)
)


def _parse_int_parameter(raw: object) -> int | None:
    """Parse a named cloud parameter as an integer when possible."""
    if raw is None:
        return None
    try:
        parsed: int = int(cast(Any, raw))
    except (TypeError, ValueError):
        return None
    return parsed


def _parse_float_parameter(raw: object) -> float | None:
    """Parse a named cloud parameter as a float when possible."""
    if raw is None:
        return None
    try:
        parsed: float = float(cast(Any, raw))
    except (TypeError, ValueError):
        return None
    return parsed


def _parse_enabled_parameter(raw: object) -> bool | None:
    """Parse a named cloud function parameter without inventing False."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None


def _validate_tenth_resolution(value: float, name: str) -> None:
    """Require a value to align with the cloud parameter's 0.1 step."""
    scaled = value * 10
    if not math.isclose(scaled, round(scaled), rel_tol=0.0, abs_tol=1e-9):
        raise ValueError(f"{name} must be a multiple of 0.1, got {value}")


class ControlEndpoints(BaseEndpoint):
    """Device control endpoints for parameters, functions, and quick charge."""

    async def read_parameters(
        self,
        inverter_sn: str,
        start_register: int = 0,
        point_number: int = 127,
        auto_retry: bool = True,
        use_cache: bool = True,
    ) -> ParameterReadResponse:
        """Read configuration parameters from inverter registers.

        IMPORTANT: The API returns parameters as FLAT key-value pairs with
        descriptive names (like "HOLD_AC_CHARGE_POWER_CMD"), NOT nested under
        a 'parameters' field or using register numbers as keys!

        Common register ranges (web interface strategy):
        - 0-126 (startRegister=0, pointNumber=127) - System config, grid protection
        - 127-253 (startRegister=127, pointNumber=127) - Additional config
        - 240-366 (startRegister=240, pointNumber=127) - Extended parameters

        Critical registers (verified on 18KPV):
        - Register 21: Function enable bit field (27 bits including AC charge, EPS, standby)
        - Register 66: AC charge power command (HOLD_AC_CHARGE_POWER_CMD)
        - Register 67: AC charge SOC limit (HOLD_AC_CHARGE_SOC_LIMIT)
        - Register 70: AC charge schedule start (hour + minute)
        - Register 100: Battery discharge cutoff voltage
        - Register 110: System function bit field (14 bits including microgrid, eco mode)

        Example:
            >>> response = await client.control.read_parameters("1234567890", 66, 8)
            >>> # Access parameters directly from response
            >>> response.parameters["HOLD_AC_CHARGE_POWER_CMD"]
            50
            >>> response.parameters["HOLD_AC_CHARGE_SOC_LIMIT"]
            100
            >>> # Or access via model dump (includes all parameter keys at root level)
            >>> data = response.model_dump()
            >>> data["HOLD_AC_CHARGE_POWER_CMD"]
            50

            >>> # Read function enable register (27 bit fields)
            >>> response = await client.control.read_parameters("1234567890", 21, 1)
            >>> response.parameters["FUNC_AC_CHARGE"]
            True
            >>> response.parameters["FUNC_SET_TO_STANDBY"]
            False

        Args:
            inverter_sn: Inverter serial number (e.g., "1234567890")
            start_register: Starting register address
            point_number: Number of registers to read (max 127 in practice)
            auto_retry: Enable automatic retry on failure
            use_cache: Accept a response this client has cached. Pass False to
                always ask the portal; the response is not cached either.
                The reply must then also name the requested inverter and
                registers, or ``LuxpowerAPIError`` is raised.

        Returns:
            ParameterReadResponse: Contains inverterSn, deviceType, startRegister,
                pointNumber, and all parameter keys as flat attributes.
                Use .parameters property to get dict of parameter keys.

        See Also:
            - constants.REGISTER_TO_PARAM_KEYS: Verified register→parameter mappings
            - docs/registers/REGISTERS.md: Register map with evidence grades
        """
        await self.client._ensure_authenticated()

        data = {
            "inverterSn": inverter_sn,
            "startRegister": start_register,
            "pointNumber": point_number,
            "autoRetry": auto_retry,
        }

        cache_key = self._get_cache_key(
            "params", sn=inverter_sn, start=start_register, count=point_number
        )
        if not use_cache:
            self.client._response_cache.pop(cache_key, None)
        response = await self.client._request(
            "POST",
            "/WManage/web/maintain/remoteRead/read",
            data=data,
            # Without a key, no retry inside the request can hit the cache.
            cache_key=cache_key if use_cache else None,
            cache_endpoint="parameter_read",
        )
        if not use_cache:
            if not isinstance(response, dict):
                raise LuxpowerAPIError("Parameter reply is not a JSON object")
            expected = {
                "success": True,
                "inverterSn": inverter_sn,
                "startRegister": start_register,
                "pointNumber": point_number,
            }
            wrong = [
                key
                for key, value in expected.items()
                if type(response.get(key)) is not type(value) or response[key] != value
            ]
            if wrong:
                # Names only: the values may include another inverter's serial.
                raise LuxpowerAPIError(
                    f"Parameter reply does not match the request: {', '.join(wrong)}"
                )
        return ParameterReadResponse.model_validate(response)

    async def write_parameter(
        self,
        inverter_sn: str,
        hold_param: str,
        value_text: str,
        client_type: str = "WEB",
        remote_set_type: str = "NORMAL",
        *,
        single_attempt: bool = False,
    ) -> SuccessResponse:
        """Write a configuration parameter to the inverter.

         WARNING: This changes device configuration!

        Common parameters:
        - HOLD_SYSTEM_CHARGE_SOC_LIMIT: Battery charge limit (%)
        - HOLD_SYSTEM_DISCHARGE_SOC_LIMIT: Battery discharge limit (%)
        - HOLD_AC_CHARGE_POWER_CMD: AC charge power limit (kW on EG4 hybrids)
        - HOLD_FORCED_DISCHG_POWER_CMD: Forced discharge power limit (kW on EG4 hybrids)

        Args:
            inverter_sn: Inverter serial number
            hold_param: Parameter name to write
            value_text: Value to write (as string)
            client_type: Client type (WEB/APP)
            remote_set_type: Set type (NORMAL/QUICK)
            single_attempt: Send at most one write POST to the portal, also
                bypassing any middleware of an injected aiohttp session. Any
                error then means the outcome is unknown: read the parameter
                with ``use_cache=False`` before writing again. A session known
                to have expired is still renewed first; one the portal rejects
                is an error, so make an authenticated read shortly before.

        Returns:
            SuccessResponse: Operation result

        Example:
            # Set battery charge limit to 90%
            await client.control.write_parameter(
                "1234567890",
                "HOLD_SYSTEM_CHARGE_SOC_LIMIT",
                "90"
            )
        """
        await self.client._ensure_authenticated()

        data = {
            "inverterSn": inverter_sn,
            "holdParam": hold_param,
            "valueText": value_text,
            "clientType": client_type,
            "remoteSetType": remote_set_type,
        }

        response = await self.client._request(
            "POST",
            "/WManage/web/maintain/remoteSet/write",
            data=data,
            single_attempt=single_attempt,
        )
        result = SuccessResponse.model_validate(response)

        # Invalidate cache after successful write to ensure fresh data on next read
        if result.success:
            self.client.invalidate_cache_for_device(inverter_sn)

        return result

    async def write_time_parameter(
        self,
        inverter_sn: str,
        time_param: str,
        hour: int,
        minute: int,
        client_type: str = "WEB",
        remote_set_type: str = "NORMAL",
    ) -> SuccessResponse:
        """Write a schedule time boundary via the portal's atomic ``writeTime`` API.

        WARNING: This changes device configuration!

        The portal exposes ``/WManage/web/maintain/remoteSet/writeTime`` for
        schedule boundaries: a single call sets both the hour and minute of one
        boundary (e.g. ``HOLD_GEN_START_TIME_1``) atomically, avoiding the
        partial-failure mode of writing separate ``_HOUR`` / ``_MINUTE`` params.

        Args:
            inverter_sn: Inverter serial number
            time_param: Composite time parameter name
                (e.g. ``HOLD_GEN_START_TIME_1``, ``HOLD_OFF_GRID_END_TIME_2``,
                ``HOLD_PEAK_SHAVING_START_TIME_1``)
            hour: Boundary hour (0-23)
            minute: Boundary minute (0-59)
            client_type: Client type (WEB/APP)
            remote_set_type: Set type (NORMAL/QUICK)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If hour or minute is out of range
        """
        if not 0 <= hour <= 23:
            raise ValueError(f"hour must be 0-23, got {hour}")
        if not 0 <= minute <= 59:
            raise ValueError(f"minute must be 0-59, got {minute}")

        await self.client._ensure_authenticated()

        data = {
            "inverterSn": inverter_sn,
            "timeParam": time_param,
            "hour": str(hour),
            "minute": str(minute),
            "clientType": client_type,
            "remoteSetType": remote_set_type,
        }

        response = await self.client._request(
            "POST", "/WManage/web/maintain/remoteSet/writeTime", data=data
        )
        result = SuccessResponse.model_validate(response)

        # Invalidate cache after successful write to ensure fresh data on next read
        if result.success:
            self.client.invalidate_cache_for_device(inverter_sn)

        return result

    async def write_parameters(
        self,
        inverter_sn: str,
        parameters: dict[int, int],
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Write multiple configuration parameters to the inverter by register.

         WARNING: This changes device configuration!

        Each ``{address: raw_value}`` pair is translated to the server's NAMED
        singular write (``write_parameter`` holdParam/valueText) — the only
        cloud write format the portal accepts. The register address is resolved
        to its cloud param name via ``REGISTER_TO_PARAM_KEYS`` (first key only,
        for pure value registers) and the raw value is scaled to the cloud's
        string form using the canonical ``HoldingRegisterDefinition`` table
        (``ScaleFactor.NONE`` → ``str(raw)``; ``DIV_10`` → ``raw / 10``, etc.).

        The previous implementation form-encoded a nested ``data={reg: val}``
        dict, which serialised as ``data=<reg>&data=<reg>`` with the values
        dropped — a malformed body the server rejected as a no-op. Only pure
        value registers can be written this way; bitfield registers (which pack
        several named FUNC_/BIT_ params into one address) and unmapped
        registers raise ``ValueError`` rather than silently sending a bad body.

        Args:
            inverter_sn: Inverter serial number
            parameters: Dict mapping register addresses to raw register values
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Result of the last write, or the first failed
                write (remaining writes are not attempted after a failure).

        Raises:
            ValueError: If any address is a bitfield register or is not mapped
                to a single cloud parameter name.

        Live validation (2026-07-07, FlexBOSS21 52842P0581):
            Named writes with these exact names were delta-tested
            (write → readback → restore): HOLD_SYSTEM_CHARGE_VOLT_LIMIT
            (reg 228, 59.5 → 59.4 → 59.5 confirmed) and
            HOLD_AC_CHARGE_START_BATTERY_VOLTAGE (reg 158, 40 → 40.5 → 40
            confirmed, readback via reg-158 remoteRead). No-op writes were
            accepted for HOLD_ON_GRID_EOD_VOLTAGE (169),
            HOLD_LEAD_ACID_DISCHARGE_CUT_OFF_VOLT (100) and
            HOLD_AC_CHARGE_END_BATTERY_VOLTAGE (159).

        Example:
            # Set the system charge voltage limit (reg 228, ÷10 → "59.5")
            await client.control.write_parameters("1234567890", {228: 595})
        """
        if not parameters:
            return SuccessResponse(success=True)

        # Resolve every (holdParam, valueText) pair BEFORE writing anything, so a
        # bad register in the batch raises ValueError without a partial write.
        resolved = [
            self._resolve_named_write(address, raw_value)
            for address, raw_value in parameters.items()
        ]

        result = SuccessResponse(success=True)
        for hold_param, value_text in resolved:
            result = await self.write_parameter(
                inverter_sn, hold_param, value_text, client_type=client_type
            )
            if not result.success:
                return result
        return result

    @staticmethod
    def _resolve_named_write(address: int, raw_value: int) -> tuple[str, str]:
        """Resolve a raw register write to its (holdParam, valueText) named form.

        Args:
            address: Modbus holding register address
            raw_value: Raw 16-bit register value to write

        Returns:
            Tuple of (cloud param name, cloud value string)

        Raises:
            ValueError: If the address is a bitfield register (packs multiple
                named params), is a packed-time schedule register, or is not
                mapped to a cloud parameter name.
        """
        from pylxpweb.constants.registers import (
            CLOUD_WRITE_DIV10_REGISTERS,
            LOCAL_PARAM_SCALE_DIV10,
            REGISTER_TO_PARAM_KEYS,
        )
        from pylxpweb.registers import HOLDING_BY_ADDRESS
        from pylxpweb.registers.inverter_input import ScaleFactor

        # Packed-time schedule registers only exist for LOCAL packed reads; the
        # cloud schedule write path is per-field (_set_schedule) or the atomic
        # writeTime endpoint, never a single raw register value.
        if address in _SCHEDULE_REGISTER_ADDRESSES:
            raise ValueError(
                f"Register {address} is a packed-time schedule register; write "
                "schedules via _set_schedule / write_time_parameter, not "
                "write_parameters"
            )

        param_keys = REGISTER_TO_PARAM_KEYS.get(address)
        if not param_keys:
            raise ValueError(
                f"Register {address} is not mapped to a cloud parameter name; "
                "cannot write it as a named parameter"
            )
        if len(param_keys) > 1:
            raise ValueError(
                f"Register {address} is a bitfield ({len(param_keys)} named "
                "params share it); write its individual FUNC_/BIT_ params via "
                "control_function/control_bit_param instead of write_parameters"
            )

        definitions = HOLDING_BY_ADDRESS.get(address, ())
        if any(d.bit_position is not None for d in definitions):
            raise ValueError(
                f"Register {address} is a bitfield register; write its "
                "individual FUNC_/BIT_ params instead of write_parameters"
            )

        param_key = param_keys[0]

        # Signed registers: the cloud's wire format for negative values is
        # UNVALIDATED (no mapped signed register exists today — an invariant
        # test enforces that). Refuse rather than guess whether the server
        # wants "-1" or 65535.
        if any(d.signed for d in definitions):
            raise ValueError(
                f"Register {address} is signed; its cloud negative-value "
                "format is unvalidated — write it via a dedicated named "
                "setter instead of write_parameters"
            )

        # Cloud write divisor: the canonical table's ScaleFactor wins when it is
        # not NONE; otherwise fall back to the two known-DIV10 sources — the
        # _12K_* peak-shaving names (keyed by param name) and the explicit
        # cloud-write DIV10 register set (keyed by address). Both map raw
        # register units to the engineering units the portal expects.
        scale = ScaleFactor.NONE
        for d in definitions:
            if d.bit_position is None:
                scale = d.scale
                break

        if scale != ScaleFactor.NONE:
            divisor = scale.value
        elif param_key in LOCAL_PARAM_SCALE_DIV10 or address in CLOUD_WRITE_DIV10_REGISTERS:
            divisor = 10
        else:
            divisor = 1

        value_text = str(raw_value) if divisor == 1 else f"{raw_value / divisor:g}"
        return param_key, value_text

    async def control_function(
        self,
        inverter_sn: str,
        function_param: str,
        enable: bool,
        client_type: str = "WEB",
        remote_set_type: str = "NORMAL",
    ) -> SuccessResponse:
        """Enable or disable a device function.

         WARNING: This changes device state!

        Common functions:
        - FUNC_EPS_EN: Battery backup (EPS) mode
        - FUNC_SET_TO_STANDBY: Standby mode
        - FUNC_GRID_PEAK_SHAVING: Peak shaving mode

        Args:
            inverter_sn: Inverter serial number
            function_param: Function parameter name
            enable: Enable or disable the function
            client_type: Client type (WEB/APP)
            remote_set_type: Set type (NORMAL/QUICK)

        Returns:
            SuccessResponse: Operation result

        Example:
            # Enable EPS mode
            await client.control.control_function(
                "1234567890",
                "FUNC_EPS_EN",
                True
            )

            # Disable standby mode
            await client.control.control_function(
                "1234567890",
                "FUNC_SET_TO_STANDBY",
                False
            )
        """
        await self.client._ensure_authenticated()

        data = {
            "inverterSn": inverter_sn,
            "functionParam": function_param,
            "enable": "true" if enable else "false",
            "clientType": client_type,
            "remoteSetType": remote_set_type,
        }

        response = await self.client._request(
            "POST", "/WManage/web/maintain/remoteSet/functionControl", data=data
        )
        result = SuccessResponse.model_validate(response)

        # Invalidate cache after successful write to ensure fresh data on next read
        if result.success:
            self.client.invalidate_cache_for_device(inverter_sn)

        return result

    async def control_bit_param(
        self,
        inverter_sn: str,
        bit_param: str,
        value: int,
        client_type: str = "WEB",
        remote_set_type: str = "NORMAL",
    ) -> SuccessResponse:
        """Set a bit-level parameter on a device.

         WARNING: This changes device configuration!

        Bit parameters control individual feature toggles that are distinct
        from hold register writes and function controls. Used primarily for
        GridBOSS/MID device smart port mode configuration.

        Common bit parameters:
        - BIT_MIDBOX_SP_MODE_1: Smart Port 1 mode (0=Off, 1=Smart Load, 2=AC Couple)
        - BIT_MIDBOX_SP_MODE_2: Smart Port 2 mode
        - BIT_MIDBOX_SP_MODE_3: Smart Port 3 mode
        - BIT_MIDBOX_SP_MODE_4: Smart Port 4 mode

        Args:
            inverter_sn: Device serial number (GridBOSS or inverter)
            bit_param: Bit parameter name (e.g., "BIT_MIDBOX_SP_MODE_1")
            value: Value to set
            client_type: Client type (WEB/APP)
            remote_set_type: Set type (NORMAL/QUICK)

        Returns:
            SuccessResponse: Operation result

        Example:
            # Set Smart Port 1 to AC Couple mode
            await client.control.control_bit_param(
                "1234567890",
                "BIT_MIDBOX_SP_MODE_1",
                2
            )
        """
        await self.client._ensure_authenticated()

        data = {
            "inverterSn": inverter_sn,
            "bitParam": bit_param,
            "value": value,
            "clientType": client_type,
            "remoteSetType": remote_set_type,
        }

        response = await self.client._request(
            "POST", "/WManage/web/maintain/remoteSet/bitParamControl", data=data
        )
        result = SuccessResponse.model_validate(response)

        if result.success:
            self.client.invalidate_cache_for_device(inverter_sn)

        return result

    async def start_quick_charge(
        self,
        inverter_sn: str,
        client_type: str = "WEB",
        *,
        minute: int | None = None,
    ) -> SuccessResponse:
        """Start quick charge operation.

         WARNING: This starts charging!

        Args:
            inverter_sn: Inverter serial number
            minute: Optional charge duration in minutes. The newer EG4 firmware
                accepts a ``minute`` parameter to run a fixed-duration quick
                charge (confirmed on an 18kPV via the cloud API). Omitting it
                preserves the legacy behaviour (charge until manually stopped).
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If minute is provided and is not a positive integer

        Example:
            result = await client.control.start_quick_charge("1234567890")
            if result.success:
                print("Quick charge started successfully")

            # Run a fixed 30-minute quick charge (new firmware)
            await client.control.start_quick_charge("1234567890", minute=30)
        """
        if minute is not None and (
            not isinstance(minute, int) or isinstance(minute, bool) or minute <= 0
        ):
            raise ValueError(f"minute must be a positive integer, got {minute!r}")

        await self.client._ensure_authenticated()

        data: dict[str, Any] = {"inverterSn": inverter_sn, "clientType": client_type}
        if minute is not None:
            data["minute"] = minute

        response = await self.client._request(
            "POST", "/WManage/web/config/quickCharge/start", data=data
        )
        result = SuccessResponse.model_validate(response)
        # The status endpoint is cached (~1 min); refresh it so a freshly
        # started charge is reflected immediately instead of after expiry.
        if result.success:
            self.client.invalidate_cache_for_device(inverter_sn)
        return result

    async def stop_quick_charge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Stop quick charge operation.

         WARNING: This stops charging!

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            result = await client.control.stop_quick_charge("1234567890")
            if result.success:
                print("Quick charge stopped successfully")
        """
        await self.client._ensure_authenticated()

        data = {"inverterSn": inverter_sn, "clientType": client_type}

        response = await self.client._request(
            "POST", "/WManage/web/config/quickCharge/stop", data=data
        )
        result = SuccessResponse.model_validate(response)
        # Shares the cached status endpoint with start; refresh so the stop
        # is reflected immediately.
        if result.success:
            self.client.invalidate_cache_for_device(inverter_sn)
        return result

    async def get_quick_charge_status(self, inverter_sn: str) -> QuickChargeStatus:
        """Get current quick charge operation status.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            QuickChargeStatus: Quick charge status

        Example:
            status = await client.control.get_quick_charge_status("1234567890")
            if status.is_charging:
                print("Quick charge is active")
        """
        await self.client._ensure_authenticated()

        data = {"inverterSn": inverter_sn}

        cache_key = self._get_cache_key("quick_charge", serialNum=inverter_sn)
        response = await self.client._request(
            "POST",
            "/WManage/web/config/quickCharge/getStatusInfo",
            data=data,
            cache_key=cache_key,
            cache_endpoint="quick_charge_status",
        )
        return QuickChargeStatus.model_validate(response)

    async def start_quick_discharge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Start quick discharge operation.

         WARNING: This starts discharging!

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            result = await client.control.start_quick_discharge("1234567890")
            if result.success:
                print("Quick discharge started successfully")
        """
        await self.client._ensure_authenticated()

        data = {"inverterSn": inverter_sn, "clientType": client_type}

        response = await self.client._request(
            "POST", "/WManage/web/config/quickDischarge/start", data=data
        )
        return SuccessResponse.model_validate(response)

    async def stop_quick_discharge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Stop quick discharge operation.

         WARNING: This stops discharging!

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            result = await client.control.stop_quick_discharge("1234567890")
            if result.success:
                print("Quick discharge stopped successfully")
        """
        await self.client._ensure_authenticated()

        data = {"inverterSn": inverter_sn, "clientType": client_type}

        response = await self.client._request(
            "POST", "/WManage/web/config/quickDischarge/stop", data=data
        )
        return SuccessResponse.model_validate(response)

    # ============================================================================
    # Private Helpers
    # ============================================================================

    async def _get_function_status(self, inverter_sn: str, register: int, param_key: str) -> bool:
        """Read a single function register and return a boolean flag.

        Consolidates the repeated pattern of reading one register and extracting
        a named boolean parameter from the response.

        Args:
            inverter_sn: Inverter serial number
            register: Starting register address (e.g., 21, 110, 233)
            param_key: Parameter key to extract (e.g., "FUNC_EPS_EN")

        Returns:
            True if the function is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the portal's answer lacks the parameter
        """
        response = await self.read_parameters(inverter_sn, register, 1)
        return bool(self._require_parameter(response.parameters, param_key))

    @staticmethod
    def _require_parameter(parameters: dict[str, Any], param_key: str) -> Any:
        """Return a parameter, or raise: a missing one must not pass for 0 or off."""
        value = parameters.get(param_key)
        if value in (None, ""):
            raise LuxpowerDeviceError(f"Parameter {param_key} was missing from the cloud response")
        return value

    # ============================================================================
    # Convenience Helper Methods
    # ============================================================================

    async def enable_battery_backup(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable battery backup (EPS) mode.

        Convenience wrapper for control_function(..., "FUNC_EPS_EN", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_battery_backup("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_EPS_EN", True, client_type=client_type
        )

    async def disable_battery_backup(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable battery backup (EPS) mode.

        Convenience wrapper for control_function(..., "FUNC_EPS_EN", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_battery_backup("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_EPS_EN", False, client_type=client_type
        )

    async def enable_battery_backup_ctrl(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable battery backup control mode (working mode).

        This controls FUNC_BATTERY_BACKUP_CTRL, which is distinct from
        FUNC_EPS_EN (EPS/off-grid mode). Battery backup control is a
        working mode setting that affects how the inverter manages
        battery reserves for backup power.

        Convenience wrapper for control_function(..., "FUNC_BATTERY_BACKUP_CTRL", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_battery_backup_ctrl("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_BATTERY_BACKUP_CTRL", True, client_type=client_type
        )

    async def disable_battery_backup_ctrl(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable battery backup control mode (working mode).

        This controls FUNC_BATTERY_BACKUP_CTRL, which is distinct from
        FUNC_EPS_EN (EPS/off-grid mode). Battery backup control is a
        working mode setting that affects how the inverter manages
        battery reserves for backup power.

        Convenience wrapper for control_function(..., "FUNC_BATTERY_BACKUP_CTRL", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_battery_backup_ctrl("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_BATTERY_BACKUP_CTRL", False, client_type=client_type
        )

    async def get_battery_backup_ctrl_status(self, inverter_sn: str) -> bool:
        """Get battery backup control enabled status via cloud API.

        Reads register 233 and extracts FUNC_BATTERY_BACKUP_CTRL.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if battery backup control is enabled

        Example:
            >>> enabled = await client.control.get_battery_backup_ctrl_status("1234567890")
        """
        return await self._get_function_status(inverter_sn, 233, "FUNC_BATTERY_BACKUP_CTRL")

    async def enable_normal_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable normal operating mode (power on).

        Convenience wrapper for control_function(..., "FUNC_SET_TO_STANDBY", True).
        Note: FUNC_SET_TO_STANDBY = True means NOT in standby (normal mode).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_normal_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_SET_TO_STANDBY", True, client_type=client_type
        )

    async def enable_standby_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable standby mode (power off).

        Convenience wrapper for control_function(..., "FUNC_SET_TO_STANDBY", False).
        Note: FUNC_SET_TO_STANDBY = False means standby mode is active.

        WARNING: This powers off the inverter!

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_standby_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_SET_TO_STANDBY", False, client_type=client_type
        )

    async def enable_grid_peak_shaving(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable grid peak shaving mode.

        Convenience wrapper for control_function(..., "FUNC_GRID_PEAK_SHAVING", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_grid_peak_shaving("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_GRID_PEAK_SHAVING", True, client_type=client_type
        )

    async def disable_grid_peak_shaving(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable grid peak shaving mode.

        Convenience wrapper for control_function(..., "FUNC_GRID_PEAK_SHAVING", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_grid_peak_shaving("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_GRID_PEAK_SHAVING", False, client_type=client_type
        )

    async def get_battery_backup_status(self, inverter_sn: str) -> bool:
        """Get battery backup (EPS) enabled status.

        Reads register 21 (function enable) and extracts FUNC_EPS_EN bit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if EPS mode is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_battery_backup_status("1234567890")
            >>> if enabled:
            >>>     print("EPS mode is active")
        """
        return await self._get_function_status(inverter_sn, 21, "FUNC_EPS_EN")

    # ============================================================================
    # Working Mode Controls (Issue #16)
    # ============================================================================

    async def enable_ac_charge_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable AC charge mode to allow battery charging from grid.

        Convenience wrapper for control_function(..., "FUNC_AC_CHARGE", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_ac_charge_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_AC_CHARGE", True, client_type=client_type
        )

    async def disable_ac_charge_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable AC charge mode.

        Convenience wrapper for control_function(..., "FUNC_AC_CHARGE", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_ac_charge_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_AC_CHARGE", False, client_type=client_type
        )

    async def get_ac_charge_mode_status(self, inverter_sn: str) -> bool:
        """Get current AC charge mode status.

        Reads register 21 (function enable) and extracts FUNC_AC_CHARGE bit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if AC charge mode is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_ac_charge_mode_status("1234567890")
            >>> if enabled:
            >>>     print("AC charge mode is active")
        """
        return await self._get_function_status(inverter_sn, 21, "FUNC_AC_CHARGE")

    async def enable_pv_charge_priority(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable PV charge priority mode during specified hours.

        Convenience wrapper for control_function(..., "FUNC_FORCED_CHG_EN", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_pv_charge_priority("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_FORCED_CHG_EN", True, client_type=client_type
        )

    async def disable_pv_charge_priority(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable PV charge priority mode.

        Convenience wrapper for control_function(..., "FUNC_FORCED_CHG_EN", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_pv_charge_priority("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_FORCED_CHG_EN", False, client_type=client_type
        )

    async def get_pv_charge_priority_status(self, inverter_sn: str) -> bool:
        """Get current PV charge priority status.

        Reads register 21 (function enable) and extracts FUNC_FORCED_CHG_EN bit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if PV charge priority is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_pv_charge_priority_status("1234567890")
            >>> if enabled:
            >>>     print("PV charge priority mode is active")
        """
        return await self._get_function_status(inverter_sn, 21, "FUNC_FORCED_CHG_EN")

    async def enable_forced_discharge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable forced discharge mode for grid export.

        Convenience wrapper for control_function(..., "FUNC_FORCED_DISCHG_EN", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_forced_discharge("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_FORCED_DISCHG_EN", True, client_type=client_type
        )

    async def disable_forced_discharge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable forced discharge mode.

        Convenience wrapper for control_function(..., "FUNC_FORCED_DISCHG_EN", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_forced_discharge("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_FORCED_DISCHG_EN", False, client_type=client_type
        )

    async def get_forced_discharge_status(self, inverter_sn: str) -> bool:
        """Get current forced discharge status.

        Reads register 21 (function enable) and extracts FUNC_FORCED_DISCHG_EN bit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if forced discharge is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_forced_discharge_status("1234567890")
            >>> if enabled:
            >>>     print("Forced discharge mode is active")
        """
        return await self._get_function_status(inverter_sn, 21, "FUNC_FORCED_DISCHG_EN")

    async def enable_feed_in_grid(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable feed-in to grid ("Grid Sell Back" in the EG4 web UI).

        Convenience wrapper for control_function(..., "FUNC_FEED_IN_GRID_EN", True).
        Register 21 bit 15, live-verified (GH eg4_web_monitor#135).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_feed_in_grid("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_FEED_IN_GRID_EN", True, client_type=client_type
        )

    async def disable_feed_in_grid(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable feed-in to grid ("Grid Sell Back" in the EG4 web UI).

        Convenience wrapper for control_function(..., "FUNC_FEED_IN_GRID_EN", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_feed_in_grid("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_FEED_IN_GRID_EN", False, client_type=client_type
        )

    async def get_feed_in_grid_status(self, inverter_sn: str) -> bool:
        """Get current feed-in grid (Grid Sell Back) status.

        Reads register 21 (function enable) and extracts FUNC_FEED_IN_GRID_EN
        (bit 15).

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if feed-in to grid is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_feed_in_grid_status("1234567890")
            >>> if enabled:
            >>>     print("Grid sell back is active")
        """
        return await self._get_function_status(inverter_sn, 21, "FUNC_FEED_IN_GRID_EN")

    async def enable_pv_sell_to_grid(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable PV sell to grid ("Export PV Only" in the EG4 web UI).

        Convenience wrapper for control_function(..., "FUNC_PV_SELL_TO_GRID_EN", True).
        Register 179 bit 3, pinned 2026-06-12 via live cloud toggles
        raw-verified on both a FlexBOSS21 and an 18kPV (raw 0x104c <->
        0x1044, single bit 3); the local Modbus write path is
        HybridInverter.set_pv_sell_to_grid (GH eg4_web_monitor#135).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_pv_sell_to_grid("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_PV_SELL_TO_GRID_EN", True, client_type=client_type
        )

    async def disable_pv_sell_to_grid(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable PV sell to grid ("Export PV Only" in the EG4 web UI).

        Convenience wrapper for control_function(..., "FUNC_PV_SELL_TO_GRID_EN", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_pv_sell_to_grid("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_PV_SELL_TO_GRID_EN", False, client_type=client_type
        )

    async def get_pv_sell_to_grid_status(self, inverter_sn: str) -> bool:
        """Get current PV sell to grid (Export PV Only) status.

        Reads register 179 (extended function enable) and extracts
        FUNC_PV_SELL_TO_GRID_EN — live single-register reads confirm the
        cloud returns it for that window (18kPV + FlexBOSS21, 2026-06-12).

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if Export PV Only is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_pv_sell_to_grid_status("1234567890")
            >>> if enabled:
            >>>     print("Export PV Only is active")
        """
        return await self._get_function_status(inverter_sn, 179, "FUNC_PV_SELL_TO_GRID_EN")

    async def get_inverter_ac_couple_status(self, inverter_sn: str) -> bool:
        """Get the inverter-level AC couple function status.

        Reads register 179 (extended function enable) and extracts
        FUNC_AC_COUPLING_FUNCTION — the bit-11 counterpart of
        :meth:`get_pv_sell_to_grid_status`, one register read rather than the
        three-range read :meth:`get_inverter_ac_couple_soc_limits` needs for
        the SOC window beside it. Use that method instead when the SOC
        thresholds are wanted too, or when an ABSENT parameter must stay
        distinguishable from a real ``False`` — it returns ``None`` there,
        whereas this boolean getter reads absent as ``False`` like every
        other ``_get_function_status`` caller.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if the AC couple function is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_inverter_ac_couple_status(
            ...     "1234567890"
            ... )
        """
        return await self._get_function_status(inverter_sn, 179, "FUNC_AC_COUPLING_FUNCTION")

    async def enable_fast_zero_export(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable Fast Zero Export ("Fast Zero Export" in both web UIs).

        Convenience wrapper for control_function(..., "FUNC_RUN_WITHOUT_GRID",
        True). Register 110 bit 1 — "FunctionEn1.ubFastZeroExport" in the LXP
        protocol PDF; the EG4 and Luxpower web UIs both toggle the
        FUNC_RUN_WITHOUT_GRID cloud param for their Grid Sell tab button
        (GH eg4_web_monitor#135 + #274 screenshots). Speeds up the
        zero-export control loop (import control slows down); the vendors
        advise selecting it as the opposite of Grid Sell Back.

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_fast_zero_export("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_RUN_WITHOUT_GRID", True, client_type=client_type
        )

    async def disable_fast_zero_export(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable Fast Zero Export.

        Convenience wrapper for control_function(..., "FUNC_RUN_WITHOUT_GRID",
        False); see :meth:`enable_fast_zero_export` for the register pin.

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_fast_zero_export("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_RUN_WITHOUT_GRID", False, client_type=client_type
        )

    async def get_fast_zero_export_status(self, inverter_sn: str) -> bool:
        """Get current Fast Zero Export status.

        Reads register 110 (system function enable) and extracts
        FUNC_RUN_WITHOUT_GRID (bit 1 — same position in the base and SNA
        register-110 tables).

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if Fast Zero Export is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_fast_zero_export_status("1234567890")
            >>> if enabled:
            >>>     print("Fast Zero Export is active")
        """
        return await self._get_function_status(inverter_sn, 110, "FUNC_RUN_WITHOUT_GRID")

    async def enable_peak_shaving_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable grid peak shaving mode.

        Convenience wrapper for control_function(..., "FUNC_GRID_PEAK_SHAVING", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_peak_shaving_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_GRID_PEAK_SHAVING", True, client_type=client_type
        )

    async def disable_peak_shaving_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable grid peak shaving mode.

        Convenience wrapper for control_function(..., "FUNC_GRID_PEAK_SHAVING", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_peak_shaving_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_GRID_PEAK_SHAVING", False, client_type=client_type
        )

    async def get_peak_shaving_mode_status(self, inverter_sn: str) -> bool:
        """Get current peak shaving mode status.

        Reads register 179 (extended function enable) and extracts
        FUNC_GRID_PEAK_SHAVING (bit 7).  Previously this read register 21,
        which never returns the key — live single-register named reads
        (18kPV + FlexBOSS21, 2026-06-12) show FUNC_GRID_PEAK_SHAVING only
        in the (179, 1) response, so the old read always reported False.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if peak shaving mode is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_peak_shaving_mode_status("1234567890")
            >>> if enabled:
            >>>     print("Peak shaving mode is active")
        """
        return await self._get_function_status(inverter_sn, 179, "FUNC_GRID_PEAK_SHAVING")

    # ============================================================================
    # Green Mode Controls (Off-Grid Mode in Web Monitor)
    # ============================================================================

    async def enable_green_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable green mode (off-grid mode in the web monitoring display).

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface. When enabled, the inverter operates in
        an off-grid optimized configuration.

        Note: This is FUNC_GREEN_EN in register 110, distinct from FUNC_EPS_EN
        (battery backup/EPS mode) in register 21.

        Convenience wrapper for control_function(..., "FUNC_GREEN_EN", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_green_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_GREEN_EN", True, client_type=client_type
        )

    async def disable_green_mode(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable green mode (off-grid mode in the web monitoring display).

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface. When disabled, the inverter operates in
        standard grid-tied configuration.

        Note: This is FUNC_GREEN_EN in register 110, distinct from FUNC_EPS_EN
        (battery backup/EPS mode) in register 21.

        Convenience wrapper for control_function(..., "FUNC_GREEN_EN", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_green_mode("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_GREEN_EN", False, client_type=client_type
        )

    async def get_green_mode_status(self, inverter_sn: str) -> bool:
        """Get current green mode (off-grid mode) status.

        Green Mode controls the off-grid operating mode toggle visible in the
        EG4 web monitoring interface.

        Reads register 110 (system functions) and extracts FUNC_GREEN_EN bit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if green mode is enabled, False otherwise

        Example:
            >>> enabled = await client.control.get_green_mode_status("1234567890")
            >>> if enabled:
            >>>     print("Green mode (off-grid) is active")
        """
        return await self._get_function_status(inverter_sn, 110, "FUNC_GREEN_EN")

    # ============================================================================
    # Schedule Controls (Cloud API) - Generic infrastructure
    # ============================================================================

    async def _set_schedule(
        self,
        inverter_sn: str,
        schedule_type: ScheduleType,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set a time period schedule via cloud API (generic helper).

        Two write conventions, selected per schedule family:

        - Classic families (AC Charge/First, Forced Charge/Discharge) write four
          separate ``{prefix}_{START|END}_{HOUR|MINUTE}{suffix}`` params. Period
          0 is unsuffixed, periods 1-2 use ``_1``/``_2``.
        - writeTime families (Generator/Off-Grid/Peak Shaving) issue two atomic
          ``writeTime`` calls — one per boundary — using the composite
          ``{prefix}_{START|END}_TIME{suffix}`` param, where all windows are
          suffixed ``_1..._N`` (no bare window). This avoids the classic
          convention's two-call partial-failure window.

        Args:
            inverter_sn: Inverter serial number
            schedule_type: Which schedule to set
            period: Time period index (0-based; valid range depends on family)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        config = SCHEDULE_CONFIGS[schedule_type]
        if not 0 <= period < config.periods:
            raise ValueError(f"period must be 0-{config.periods - 1}, got {period}")
        for name, value, upper in [
            ("start_hour", start_hour, 23),
            ("start_minute", start_minute, 59),
            ("end_hour", end_hour, 23),
            ("end_minute", end_minute, 59),
        ]:
            if not 0 <= value <= upper:
                raise ValueError(f"{name} must be 0-{upper}, got {value}")

        prefix = config.cloud_prefix
        suffix = config.period_suffixes[period]

        if config.write_via_time_api:
            # Write the start boundary first; if it fails, return that failure
            # immediately without writing the end boundary (which would leave a
            # half-applied schedule window).
            start_result = await self.write_time_parameter(
                inverter_sn,
                f"{prefix}_START_TIME{suffix}",
                start_hour,
                start_minute,
                client_type=client_type,
            )
            if not start_result.success:
                return start_result
            return await self.write_time_parameter(
                inverter_sn,
                f"{prefix}_END_TIME{suffix}",
                end_hour,
                end_minute,
                client_type=client_type,
            )

        # Classic four-param path: stop at the first failed write so we don't
        # push later fields over a schedule that was only partially accepted.
        start_hour_result = await self.write_parameter(
            inverter_sn,
            f"{prefix}_START_HOUR{suffix}",
            str(start_hour),
            client_type=client_type,
        )
        if not start_hour_result.success:
            return start_hour_result
        start_minute_result = await self.write_parameter(
            inverter_sn,
            f"{prefix}_START_MINUTE{suffix}",
            str(start_minute),
            client_type=client_type,
        )
        if not start_minute_result.success:
            return start_minute_result
        end_hour_result = await self.write_parameter(
            inverter_sn,
            f"{prefix}_END_HOUR{suffix}",
            str(end_hour),
            client_type=client_type,
        )
        if not end_hour_result.success:
            return end_hour_result
        return await self.write_parameter(
            inverter_sn,
            f"{prefix}_END_MINUTE{suffix}",
            str(end_minute),
            client_type=client_type,
        )

    async def _get_schedule(
        self,
        inverter_sn: str,
        schedule_type: ScheduleType,
        period: int,
    ) -> dict[str, int]:
        """Read a time period schedule via cloud API (generic helper).

        Args:
            inverter_sn: Inverter serial number
            schedule_type: Which schedule to read
            period: Time period index (0-based; valid range depends on family)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range for the family
            LuxpowerDeviceError: If a time is missing from the portal's answer
                or is not a number

        Note:
            Peak Shaving reports its schedule under the interleaved
            ``LSP_HOLD_DIS_CHG_POWER_TIME_{n}`` params rather than the
            ``{prefix}_{START|END}_{HOUR|MINUTE}`` convention; the config's
            ``read_lsp_base`` selects that path.
        """
        config = SCHEDULE_CONFIGS[schedule_type]
        if not 0 <= period < config.periods:
            raise ValueError(f"period must be 0-{config.periods - 1}, got {period}")

        params = await self.read_device_parameters_ranges(inverter_sn)

        def _clock_field(name: str, value: object, upper: int) -> int:
            """Coerce a cloud schedule field to an int in ``[0, upper]``.

            The cloud API can leave a key out, return it as null or, rarely, send
            an out-of-range value. The last is clamped and debug-logged. A missing
            or unreadable time raises: 00:00 is a valid setting, so it must not
            stand in for one that could not be read.
            """
            try:
                parsed = int(str(value))
            except ValueError as err:
                raise LuxpowerDeviceError(
                    f"Cloud schedule field {name} is missing or not a number: {value!r}"
                ) from err
            if parsed < 0 or parsed > upper:
                clamped = max(0, min(parsed, upper))
                _LOGGER.debug(
                    "Cloud schedule field %s out of range (%d); clamped to %d",
                    name,
                    parsed,
                    clamped,
                )
                return clamped
            return parsed

        if config.read_lsp_base is not None:
            # Peak Shaving: interleaved LSP_HOLD_DIS_CHG_POWER_TIME_{n} params
            # (base+0 = start hour, +1 start minute, +2 end hour, +3 end minute).
            base = config.read_lsp_base + period * 4
            names = [f"LSP_HOLD_DIS_CHG_POWER_TIME_{base + i}" for i in range(4)]
        else:
            prefix = config.cloud_prefix
            suffix = config.period_suffixes[period]
            names = [
                f"{prefix}_START_HOUR{suffix}",
                f"{prefix}_START_MINUTE{suffix}",
                f"{prefix}_END_HOUR{suffix}",
                f"{prefix}_END_MINUTE{suffix}",
            ]

        return {
            "start_hour": _clock_field(names[0], params.get(names[0]), 23),
            "start_minute": _clock_field(names[1], params.get(names[1]), 59),
            "end_hour": _clock_field(names[2], params.get(names[2]), 23),
            "end_minute": _clock_field(names[3], params.get(names[3]), 59),
        }

    # ============================================================================
    # AC Charge Schedule Controls (Cloud API)
    # ============================================================================

    async def set_ac_charge_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set AC charge time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await client.control.set_ac_charge_schedule(
            ...     "1234567890", 0, 23, 0, 7, 0
            ... )
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.AC_CHARGE,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_ac_charge_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read AC charge time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await client.control.get_ac_charge_schedule("1234567890", 0)
            >>> schedule
            {'start_hour': 23, 'start_minute': 0, 'end_hour': 7, 'end_minute': 0}
        """
        return await self._get_schedule(inverter_sn, ScheduleType.AC_CHARGE, period)

    # ============================================================================
    # Forced Charge Schedule Controls (Cloud API)
    # ============================================================================

    async def set_forced_charge_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set forced charge (PV charge priority) time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await client.control.set_forced_charge_schedule(
            ...     "1234567890", 0, 8, 0, 16, 0
            ... )
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.FORCED_CHARGE,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_forced_charge_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read forced charge (PV charge priority) time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await client.control.get_forced_charge_schedule(
            ...     "1234567890", 0
            ... )
        """
        return await self._get_schedule(inverter_sn, ScheduleType.FORCED_CHARGE, period)

    # ============================================================================
    # Forced Discharge Schedule Controls (Cloud API)
    # ============================================================================

    async def set_forced_discharge_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set forced discharge time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await client.control.set_forced_discharge_schedule(
            ...     "1234567890", 0, 16, 0, 21, 0
            ... )
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.FORCED_DISCHARGE,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_forced_discharge_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read forced discharge time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await client.control.get_forced_discharge_schedule(
            ...     "1234567890", 0
            ... )
        """
        return await self._get_schedule(inverter_sn, ScheduleType.FORCED_DISCHARGE, period)

    # ============================================================================
    # AC First Schedule Controls (Cloud API) — off-grid/SNA working mode
    # ============================================================================

    async def set_ac_first_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set AC first time period schedule via cloud API.

        AC First is the off-grid (SNA) working mode's schedule — the portal
        exposes it only on the SNA working-mode page
        (``/WManage/web/maintain/workingMode/sna``).

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await client.control.set_ac_first_schedule(
            ...     "1234567890", 0, 8, 0, 16, 0
            ... )
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.AC_FIRST,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_ac_first_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read AC first time period schedule via cloud API.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await client.control.get_ac_first_schedule(
            ...     "1234567890", 0
            ... )
        """
        return await self._get_schedule(inverter_sn, ScheduleType.AC_FIRST, period)

    # ============================================================================
    # Generator / Off-Grid / Peak Shaving Schedule Controls (Cloud API)
    # ============================================================================
    # All three use the atomic writeTime endpoint for writes and number their
    # windows _1.._N (no bare window). Generator (regs 256-259, 2 windows) and
    # Peak Shaving (regs 209-212, 2 windows) support 2 periods; Off-Grid (regs
    # 269-274, 3 windows) supports 3.

    async def set_gen_charge_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set Generator charge time period schedule via cloud API (2 windows).

        Uses the atomic ``writeTime`` endpoint with composite
        ``HOLD_GEN_{START|END}_TIME_{1,2}`` params.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0 or 1)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.GEN_CHARGE,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_gen_charge_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read Generator charge time period schedule via cloud API (2 windows).

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0 or 1)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range
        """
        return await self._get_schedule(inverter_sn, ScheduleType.GEN_CHARGE, period)

    async def set_off_grid_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set Off-Grid time period schedule via cloud API (3 windows).

        Uses the atomic ``writeTime`` endpoint with composite
        ``HOLD_OFF_GRID_{START|END}_TIME_{1,2,3}`` params.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.OFF_GRID,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_off_grid_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read Off-Grid time period schedule via cloud API (3 windows).

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range
        """
        return await self._get_schedule(inverter_sn, ScheduleType.OFF_GRID, period)

    async def set_peak_shaving_schedule(
        self,
        inverter_sn: str,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set Peak Shaving time period schedule via cloud API (2 windows).

        Uses the atomic ``writeTime`` endpoint with composite
        ``HOLD_PEAK_SHAVING_{START|END}_TIME_{1,2}`` params. Reads report the
        schedule under interleaved ``LSP_HOLD_DIS_CHG_POWER_TIME_37..44`` params.

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0 or 1)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        return await self._set_schedule(
            inverter_sn,
            ScheduleType.PEAK_SHAVING,
            period,
            start_hour,
            start_minute,
            end_hour,
            end_minute,
            client_type,
        )

    async def get_peak_shaving_schedule(
        self,
        inverter_sn: str,
        period: int,
    ) -> dict[str, int]:
        """Read Peak Shaving time period schedule via cloud API (2 windows).

        Args:
            inverter_sn: Inverter serial number
            period: Time period index (0 or 1)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range
        """
        return await self._get_schedule(inverter_sn, ScheduleType.PEAK_SHAVING, period)

    # ============================================================================
    # AC Charge Type Controls (Cloud API)
    # ============================================================================

    async def set_ac_charge_type(
        self,
        inverter_sn: str,
        charge_type: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set AC charge type via cloud API.

        Controls what the AC charge schedule is based on. Uses the
        BIT_AC_CHARGE_TYPE bit parameter in register 120.

        Args:
            inverter_sn: Inverter serial number
            charge_type: 0 = Time, 1 = SOC/Volt, 2 = Time + SOC/Volt
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If charge_type is not 0, 1, or 2

        Example:
            >>> await client.control.set_ac_charge_type("1234567890", 0)  # Time
        """
        if charge_type not in (0, 1, 2):
            raise ValueError(f"charge_type must be 0, 1, or 2, got {charge_type}")

        return await self.control_bit_param(
            inverter_sn,
            "BIT_AC_CHARGE_TYPE",
            charge_type,
            client_type=client_type,
        )

    async def get_ac_charge_type(self, inverter_sn: str) -> int:
        """Get AC charge type via cloud API.

        Returns:
            0 = Time, 1 = SOC/Volt, 2 = Time + SOC/Volt

        Raises:
            LuxpowerDeviceError: If the portal's answer lacks the charge type

        Example:
            >>> charge_type = await client.control.get_ac_charge_type("1234567890")
            >>> charge_type  # 0 = Time
            0
        """
        params = await self.read_device_parameters_ranges(inverter_sn)
        return int(self._require_parameter(params, "BIT_AC_CHARGE_TYPE"))

    # ============================================================================
    # AC Charge SOC/Voltage Threshold Controls (Cloud API)
    # ============================================================================

    async def set_ac_charge_soc_limits(
        self,
        inverter_sn: str,
        start_soc: int,
        end_soc: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set AC charge start/stop SOC thresholds via cloud API.

        These control when AC charging starts and stops based on battery SOC.
        Active when charge type is SOC/Volt or Time+SOC/Volt.

        Args:
            inverter_sn: Inverter serial number
            start_soc: Battery SOC (%) to start AC charging (0-90)
            end_soc: Battery SOC (%) to stop AC charging (0-101; 101 = never stop)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If SOC values are out of range

        Example:
            >>> await client.control.set_ac_charge_soc_limits(
            ...     "1234567890", start_soc=20, end_soc=100
            ... )
        """
        if not 0 <= start_soc <= 90:
            raise ValueError(f"start_soc must be 0-90, got {start_soc}")
        if not 0 <= end_soc <= 101:
            raise ValueError(f"end_soc must be 0-101, got {end_soc}")

        await self.write_parameter(
            inverter_sn,
            "HOLD_AC_CHARGE_START_BATTERY_SOC",
            str(start_soc),
            client_type=client_type,
        )
        return await self.write_parameter(
            inverter_sn,
            "HOLD_AC_CHARGE_SOC_LIMIT",
            str(end_soc),
            client_type=client_type,
        )

    async def get_ac_charge_soc_limits(self, inverter_sn: str) -> dict[str, int | None]:
        """Get AC charge start/stop SOC thresholds via cloud API.

        Returns:
            Dictionary with start_soc and end_soc. A value missing from the
            portal's answer is None.

        Example:
            >>> limits = await client.control.get_ac_charge_soc_limits("1234567890")
            >>> limits
            {'start_soc': 20, 'end_soc': 100}
        """
        params: dict[str, Any] = await self.read_device_parameters_ranges(inverter_sn)
        start, end = (
            params.get(key)
            for key in ("HOLD_AC_CHARGE_START_BATTERY_SOC", "HOLD_AC_CHARGE_SOC_LIMIT")
        )
        return {
            "start_soc": None if start in (None, "") else int(start),
            "end_soc": None if end in (None, "") else int(end),
        }

    async def set_ac_charge_voltage_limits(
        self,
        inverter_sn: str,
        start_voltage: int,
        end_voltage: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set AC charge start/stop voltage thresholds via cloud API.

        Only whole volt values are accepted.

        Args:
            inverter_sn: Inverter serial number
            start_voltage: Battery voltage (V) to start AC charging (39-52)
            end_voltage: Battery voltage (V) to stop AC charging (48-59)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If voltage values are out of range

        Example:
            >>> await client.control.set_ac_charge_voltage_limits(
            ...     "1234567890", start_voltage=40, end_voltage=58
            ... )
        """
        if not 39 <= start_voltage <= 52:
            raise ValueError(f"start_voltage must be 39-52V, got {start_voltage}")
        if not 48 <= end_voltage <= 59:
            raise ValueError(f"end_voltage must be 48-59V, got {end_voltage}")

        # Cloud API expects VOLTS, not decivolts — live-refuted 2026-07-07 on a
        # FlexBOSS21: "40.5" written to HOLD_AC_CHARGE_START_BATTERY_VOLTAGE read
        # back as 40.5V, so "400" would be garbage. Format with :g so a whole
        # volt has no trailing ".0".
        start_result = await self.write_parameter(
            inverter_sn,
            "HOLD_AC_CHARGE_START_BATTERY_VOLTAGE",
            f"{start_voltage:g}",
            client_type=client_type,
        )
        if not start_result.success:
            # Don't write the end limit over a rejected start write — return
            # the failure so callers see exactly what was (not) applied.
            return start_result
        return await self.write_parameter(
            inverter_sn,
            "HOLD_AC_CHARGE_END_BATTERY_VOLTAGE",
            f"{end_voltage:g}",
            client_type=client_type,
        )

    async def get_ac_charge_voltage_limits(self, inverter_sn: str) -> dict[str, float | None]:
        """Get AC charge start/stop voltage thresholds via cloud API.

        Returns:
            Dictionary with start_voltage and end_voltage in VOLTS. A value
            missing from the portal's answer is None.

        Note:
            The cloud read returns volts (e.g. "40" or "40.5"), NOT decivolts —
            so the value is parsed as a float and returned as-is with no ÷10
            (live-verified 2026-07-07). The old ``int(...) // 10`` both truncated
            whole-volt reads to a tenth of their value and raised on fractional
            strings.

        Example:
            >>> limits = await client.control.get_ac_charge_voltage_limits("1234567890")
            >>> limits
            {'start_voltage': 40.0, 'end_voltage': 58.0}
        """
        params: dict[str, Any] = await self.read_device_parameters_ranges(inverter_sn)
        start, end = (
            params.get(key)
            for key in (
                "HOLD_AC_CHARGE_START_BATTERY_VOLTAGE",
                "HOLD_AC_CHARGE_END_BATTERY_VOLTAGE",
            )
        )
        return {
            "start_voltage": None if start in (None, "") else float(start),
            "end_voltage": None if end in (None, "") else float(end),
        }

    # ============================================================================
    # Inverter AC Couple SOC Threshold Controls (Cloud API)
    # ============================================================================
    #
    # INVERTER-LEVEL AC couple start/stop SOC, distinct from the GridBOSS/MID
    # smart-port methods (``set_ac_couple_start_soc`` / ``set_ac_couple_end_soc``
    # above), which write per-port ``MIDBOX_HOLD_AC_START_SOC_{port}``. These
    # write the inverter's own ``_12K_HOLD_AC_COUPLE_{START,END}_SOC`` holdParams
    # instead — the AC-coupled source (e.g. a grid-tied inverter on the smart
    # port) is enabled when SOC drops below START and disabled above END.
    #
    # WIRE EVIDENCE (eg4_web_monitor#352): the EG4 portal sets these via a
    # POST of ``_12K_HOLD_AC_COUPLE_START_SOC`` / ``_12K_HOLD_AC_COUPLE_END_SOC``
    # (reporter mjstrand's 12000XP v2 capture, independently confirmed by
    # ivanfmartinez and by the SNA12K-US register probe — same EG4_OFFGRID
    # family — which read back START="50", END="90"). The reporter's "STOP"
    # wording is the same END param; the wire name is ``_END_SOC``.
    #
    # CLOUD-ONLY: the LOCAL Modbus register is NOT pinned. The SNA12K-US probe
    # co-locates both SOC params onto the ``FUNC_LSP_BYPASS`` bitfield block
    # (regs 219-221 hold the 48-bit LSP-bypass bitmap in full), a known
    # block-detection artifact — a 16-bit register cannot hold 16 bit-flags AND
    # a percent. The clean sibling START/END *VOLT* params land at regs 222/223,
    # but the SOC register addresses are unverifiable from portal evidence and a
    # register claim here requires a live LOCAL probe (hardware-evidence
    # follow-up). Named cloud reads/writes are the proven path — and the path
    # the reporter actually uses.

    async def set_inverter_ac_couple_start_soc(
        self,
        inverter_sn: str,
        percent: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter AC couple START SOC threshold via cloud API.

        When battery SOC drops below this threshold, the AC-coupled source on
        the inverter's smart port is activated.

        Args:
            inverter_sn: Inverter serial number
            percent: Battery SOC (%) to start the AC-coupled source (0-100)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If percent is out of range

        Example:
            >>> # Start the AC-coupled source when SOC drops below 85%
            >>> await client.control.set_inverter_ac_couple_start_soc(
            ...     "1234567890", 85
            ... )
        """
        if not 0 <= percent <= 100:
            raise ValueError(f"percent must be 0-100, got {percent}")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_AC_COUPLE_START_SOC",
            str(percent),
            client_type=client_type,
        )

    async def set_inverter_ac_couple_end_soc(
        self,
        inverter_sn: str,
        percent: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter AC couple END SOC threshold via cloud API.

        When battery SOC rises above this threshold, the AC-coupled source on
        the inverter's smart port is deactivated.

        Args:
            inverter_sn: Inverter serial number
            percent: Battery SOC (%) to stop the AC-coupled source (0-100),
                101, OR exactly 255.

                * 101 — the Luxpower portal's End SOC help text reads "In
                  off grid mode, it exits AC couple after SOC reaches End
                  SOC. Set to 101%, allowing the AC Couple bypass to take load
                  after being fully charged" (eg4_web_monitor#768, reporter
                  screenshot, which also shows 101 typed into the field but
                  not that it was submitted). SOC never exceeds 100, so the
                  stop threshold is never reached — the same top-of-range
                  carve-out as ``set_ac_charge_soc_limits``. Whether the cloud
                  stores 101 and the firmware honours it is unverified; the
                  cloud/device rejection stays authoritative.
                * 255 — observed in four factory-state register probes (12KPV,
                  FlexBOSS18/21) as END=255 paired with START=100, and treated
                  as a disabled / "never stop" sentinel (meaning inferred from
                  that pairing). It must remain writable to restore that
                  state.

                START has neither carve-out — its disabled pair reads 100.
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If percent is outside 0-101 and not the 255 sentinel

        Example:
            >>> # Stop the AC-coupled source when SOC reaches 95%
            >>> await client.control.set_inverter_ac_couple_end_soc(
            ...     "1234567890", 95
            ... )
            >>> # Keep the AC-coupled source running after the battery is full
            >>> await client.control.set_inverter_ac_couple_end_soc(
            ...     "1234567890", 101
            ... )
            >>> # Disable the stop threshold ("never stop") sentinel
            >>> await client.control.set_inverter_ac_couple_end_soc(
            ...     "1234567890", 255
            ... )
        """
        if not (0 <= percent <= 101 or percent == 255):
            raise ValueError(f"percent must be 0-101 or 255 (disabled), got {percent}")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_AC_COUPLE_END_SOC",
            str(percent),
            client_type=client_type,
        )

    async def set_inverter_ac_couple_enabled(
        self,
        inverter_sn: str,
        enabled: bool,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Enable or disable the inverter's AC couple function via cloud API.

        Toggles ``FUNC_AC_COUPLING_FUNCTION`` — the inverter-level smart-port
        AC couple function, distinct from the GridBOSS/MID per-port
        ``FUNC_AC_COUPLE_EN_{n}`` functions (``enable_ac_couple`` /
        ``disable_ac_couple``). Disabling de-energizes the AC-coupled source
        regardless of the START/END SOC window (eg4_web_monitor#471; portal
        wire name confirmed by two independent reporters in
        eg4_web_monitor#352).

        This endpoint remains the cloud-specific route. ``HybridInverter``
        also exposes a local register 179 bit 11 path based on the lineage
        evidence in ``constants/registers.py``; eg4_web_monitor#472 tracks the
        outstanding strict raw↔named lockstep capture.

        Args:
            inverter_sn: Inverter serial number
            enabled: Enable or disable the AC couple function
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> # De-energize the smart port before a transfer-switch flip
            >>> await client.control.set_inverter_ac_couple_enabled(
            ...     "1234567890", False
            ... )
        """
        return await self.control_function(
            inverter_sn,
            "FUNC_AC_COUPLING_FUNCTION",
            enabled,
            client_type=client_type,
        )

    async def get_inverter_ac_couple_soc_limits(
        self, inverter_sn: str
    ) -> dict[str, int | bool | None]:
        """Get the inverter AC couple SOC thresholds and enable state via cloud API.

        Returns:
            Dictionary with ``start_soc``, ``end_soc`` and ``enabled``.
            ``start_soc``/``end_soc`` are the whole percent (``end_soc`` may
            also read 101, which the portal help text documents as keeping AC
            coupling after full, or the 255 "disabled/never-stop" sentinel), or
            ``None`` when the param is
            absent (the grid-tied family that lacks these reports neither) or
            non-numeric. ``None`` is used instead of 0 because 0 is itself a
            legal writable SOC. ``enabled`` is the
            ``FUNC_AC_COUPLING_FUNCTION`` state — the cloud returns function
            params as JSON booleans (string ``"true"``/``"false"`` also
            accepted defensively); absent or unparseable reads ``None``, never
            a fake ``False``.

        Example:
            >>> # Illustrative only — shape of the return value. The exact
            >>> # numbers depend on the device; a set→get round-trip through
            >>> # this cloud getter is unverified pending a live call on
            >>> # AC-couple-capable hardware.
            >>> limits = await client.control.get_inverter_ac_couple_soc_limits(
            ...     "1234567890"
            ... )
            >>> limits  # doctest: +SKIP
            {'start_soc': 85, 'end_soc': 255, 'enabled': True}
        """
        params = await self.read_device_parameters_ranges(inverter_sn)

        return {
            "start_soc": _parse_int_parameter(params.get("_12K_HOLD_AC_COUPLE_START_SOC")),
            "end_soc": _parse_int_parameter(params.get("_12K_HOLD_AC_COUPLE_END_SOC")),
            "enabled": _parse_enabled_parameter(params.get("FUNC_AC_COUPLING_FUNCTION")),
        }

    # ============================================================================
    # Inverter Smart Load Threshold Controls (Cloud API)
    # ============================================================================
    #
    # INVERTER-LEVEL smart-load settings from the portal's Smart Load tab,
    # distinct from the GridBOSS/MID per-port smart-load controls elsewhere in
    # this module. The five ``_12K_HOLD_*`` values were observed on both an
    # 18kPV and a FlexBOSS21, while a GridBOSS exposed only the function key and
    # none of these inverter threshold keys. Their absence is therefore kept as
    # ``None`` by the getter rather than replaced with a plausible-looking zero.
    #
    # CLOUD-ONLY: no local Modbus registers are pinned for these named params.
    # Reads have been observed on live hardware, but the write path has not been
    # verified on hardware and must remain routed through the named cloud API.

    async def set_inverter_smart_load_start_soc(
        self,
        inverter_sn: str,
        percent: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter smart-load START SOC threshold via cloud API.

        This configures the SOC threshold used to start the inverter-level
        smart load when the firmware is operating in SOC mode.

        Warning:
            The named cloud write path is unverified on hardware. No local
            Modbus register is pinned for this parameter.

        Args:
            inverter_sn: Inverter serial number
            percent: Battery SOC (%) to start the smart load (0-100)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If percent is out of range

        Example:
            >>> await client.control.set_inverter_smart_load_start_soc(
            ...     "1234567890", 69
            ... )
        """
        if not 0 <= percent <= 100:
            raise ValueError(f"percent must be 0-100, got {percent}")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_SMART_LOAD_START_SOC",
            str(percent),
            client_type=client_type,
        )

    async def set_inverter_smart_load_end_soc(
        self,
        inverter_sn: str,
        percent: int,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter smart-load END SOC threshold via cloud API.

        This configures the SOC threshold used to stop the inverter-level
        smart load when the firmware is operating in SOC mode.

        Warning:
            The named cloud write path is unverified on hardware. Unlike the
            AC-couple END SOC, no 255 sentinel has been observed here.

        Args:
            inverter_sn: Inverter serial number
            percent: Battery SOC (%) to stop the smart load (0-100)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If percent is out of range

        Example:
            >>> await client.control.set_inverter_smart_load_end_soc(
            ...     "1234567890", 60
            ... )
        """
        if not 0 <= percent <= 100:
            raise ValueError(f"percent must be 0-100, got {percent}")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_SMART_LOAD_END_SOC",
            str(percent),
            client_type=client_type,
        )

    async def set_inverter_smart_load_start_pv_power(
        self,
        inverter_sn: str,
        kilowatts: float,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter smart-load START PV power threshold via cloud API.

        The named cloud parameter carries human-readable kilowatts with 0.1 kW
        resolution. The 100 kW upper bound is a defensive sanity ceiling, not
        a firmware-confirmed maximum.

        Warning:
            The named cloud write path is unverified on hardware. No local
            Modbus register is pinned for this parameter.

        Args:
            inverter_sn: Inverter serial number
            kilowatts: PV power (kW) required to start the smart load (0-100)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If kilowatts is out of range or not a multiple of 0.1

        Example:
            >>> await client.control.set_inverter_smart_load_start_pv_power(
            ...     "1234567890", 0.5
            ... )
        """
        if not 0 <= kilowatts <= 100:
            raise ValueError(f"kilowatts must be 0-100, got {kilowatts}")
        _validate_tenth_resolution(kilowatts, "kilowatts")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_START_PV_POWER",
            f"{kilowatts:g}",
            client_type=client_type,
        )

    async def set_inverter_smart_load_start_volt(
        self,
        inverter_sn: str,
        volts: float,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter smart-load START voltage threshold via cloud API.

        The named cloud parameter carries volts, not decivolts, with 0.1 V
        resolution. The 100 V upper bound is a defensive sanity ceiling for
        48 V-class battery banks, not a firmware-confirmed maximum.

        Warning:
            The named cloud write path is unverified on hardware. No local
            Modbus register is pinned for this parameter.

        Args:
            inverter_sn: Inverter serial number
            volts: Battery voltage (V) to start the smart load (0-100)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If volts is out of range or not a multiple of 0.1

        Example:
            >>> await client.control.set_inverter_smart_load_start_volt(
            ...     "1234567890", 54.0
            ... )
        """
        if not 0 <= volts <= 100:
            raise ValueError(f"volts must be 0-100, got {volts}")
        _validate_tenth_resolution(volts, "volts")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_SMART_LOAD_START_VOLT",
            f"{volts:g}",
            client_type=client_type,
        )

    async def set_inverter_smart_load_end_volt(
        self,
        inverter_sn: str,
        volts: float,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Set the inverter smart-load END voltage threshold via cloud API.

        The named cloud parameter carries volts, not decivolts, with 0.1 V
        resolution. The 100 V upper bound is a defensive sanity ceiling for
        48 V-class battery banks, not a firmware-confirmed maximum.

        Warning:
            The named cloud write path is unverified on hardware. No local
            Modbus register is pinned for this parameter.

        Args:
            inverter_sn: Inverter serial number
            volts: Battery voltage (V) to stop the smart load (0-100)
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If volts is out of range or not a multiple of 0.1

        Example:
            >>> await client.control.set_inverter_smart_load_end_volt(
            ...     "1234567890", 48.0
            ... )
        """
        if not 0 <= volts <= 100:
            raise ValueError(f"volts must be 0-100, got {volts}")
        _validate_tenth_resolution(volts, "volts")

        return await self.write_parameter(
            inverter_sn,
            "_12K_HOLD_SMART_LOAD_END_VOLT",
            f"{volts:g}",
            client_type=client_type,
        )

    async def set_inverter_smart_load_enabled(
        self,
        inverter_sn: str,
        enabled: bool,
        client_type: str = "WEB",
    ) -> SuccessResponse:
        """Enable or disable the inverter's smart-load function via cloud API.

        Toggles ``FUNC_SMART_LOAD_ENABLE`` — the inverter-level Smart Load tab
        function, distinct from the GridBOSS/MID per-port
        ``FUNC_SMART_LOAD_EN_{n}`` functions (``enable_smart_load`` /
        ``disable_smart_load``). These controls target different hardware and
        must not be confused.

        Cloud-routed: no local Modbus register is pinned for this function, and
        the named cloud write path remains unverified on hardware.

        Args:
            inverter_sn: Inverter serial number
            enabled: Enable or disable the inverter smart-load function
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> await client.control.set_inverter_smart_load_enabled(
            ...     "1234567890", True
            ... )
        """
        return await self.control_function(
            inverter_sn,
            "FUNC_SMART_LOAD_ENABLE",
            enabled,
            client_type=client_type,
        )

    async def get_inverter_smart_load_limits(
        self, inverter_sn: str
    ) -> dict[str, int | float | bool | None]:
        """Get inverter smart-load thresholds and enable state via cloud API.

        Returns:
            Dictionary with ``start_soc``, ``end_soc``, ``start_pv_power``,
            ``start_volt``, ``end_volt`` and ``enabled``. SOC values are whole
            percentages; PV power is in kilowatts; voltage values are in volts.
            Any absent, non-numeric or otherwise unparseable field is ``None``.
            This preserves the distinction from legal numeric zeroes and from
            a real disabled (``False``) function state. Function params arrive
            as JSON booleans; string ``"true"``/``"false"`` is also accepted
            defensively.

        Example:
            >>> # Illustrative only — shape of the return value. The exact
            >>> # numbers depend on the device; a set→get round-trip through
            >>> # this cloud getter is unverified pending a live call on
            >>> # smart-load-capable hardware.
            >>> limits = await client.control.get_inverter_smart_load_limits(
            ...     "1234567890"
            ... )
            >>> limits  # doctest: +SKIP
            {'start_soc': 90, 'end_soc': 60, 'start_pv_power': 0.5,
             'start_volt': 54.0, 'end_volt': 48.0, 'enabled': False}
        """
        params = await self.read_device_parameters_ranges(inverter_sn)

        return {
            "start_soc": _parse_int_parameter(params.get("_12K_HOLD_SMART_LOAD_START_SOC")),
            "end_soc": _parse_int_parameter(params.get("_12K_HOLD_SMART_LOAD_END_SOC")),
            "start_pv_power": _parse_float_parameter(params.get("_12K_HOLD_START_PV_POWER")),
            "start_volt": _parse_float_parameter(params.get("_12K_HOLD_SMART_LOAD_START_VOLT")),
            "end_volt": _parse_float_parameter(params.get("_12K_HOLD_SMART_LOAD_END_VOLT")),
            "enabled": _parse_enabled_parameter(params.get("FUNC_SMART_LOAD_ENABLE")),
        }

    # ============================================================================
    # Sporadic Charge Controls (Cloud API)
    # ============================================================================

    async def enable_sporadic_charge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Enable sporadic charge via cloud API.

        Sporadic charge is controlled via FUNC_SPORADIC_CHARGE (register 233,
        bit 12). Confirmed via web UI toggle + Modbus read on FlexBOSS21.

        Convenience wrapper for control_function(..., "FUNC_SPORADIC_CHARGE", True).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.enable_sporadic_charge("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_SPORADIC_CHARGE", True, client_type=client_type
        )

    async def disable_sporadic_charge(
        self, inverter_sn: str, client_type: str = "WEB"
    ) -> SuccessResponse:
        """Disable sporadic charge via cloud API.

        Convenience wrapper for control_function(..., "FUNC_SPORADIC_CHARGE", False).

        Args:
            inverter_sn: Inverter serial number
            client_type: Client type (WEB/APP)

        Returns:
            SuccessResponse: Operation result

        Example:
            >>> result = await client.control.disable_sporadic_charge("1234567890")
            >>> result.success
            True
        """
        return await self.control_function(
            inverter_sn, "FUNC_SPORADIC_CHARGE", False, client_type=client_type
        )

    async def get_sporadic_charge_status(self, inverter_sn: str) -> bool:
        """Get sporadic charge enabled status via cloud API.

        Reads register 233 and extracts FUNC_SPORADIC_CHARGE bit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            bool: True if sporadic charge is enabled

        Example:
            >>> enabled = await client.control.get_sporadic_charge_status("1234567890")
        """
        return await self._get_function_status(inverter_sn, 233, "FUNC_SPORADIC_CHARGE")

    # ============================================================================
    # Utility Methods
    # ============================================================================

    async def read_device_parameters_ranges(self, inverter_sn: str) -> dict[str, int | bool]:
        """Read all device parameters across three common register ranges.

        This method combines three read_parameters() calls:
        - Range 1: 0-126 (System config, grid protection)
        - Range 2: 127-253 (Additional config)
        - Range 3: 240-366 (Extended parameters)

        Args:
            inverter_sn: Inverter serial number

        Returns:
            dict: Combined parameters from all three ranges

        Example:
            >>> params = await client.control.read_device_parameters_ranges("1234567890")
            >>> params["HOLD_AC_CHARGE_POWER_CMD"]
            50
            >>> params["FUNC_EPS_EN"]
            True
        """
        # Read all three ranges concurrently
        range1_task = self.read_parameters(inverter_sn, 0, 127)
        range2_task = self.read_parameters(inverter_sn, 127, 127)
        range3_task = self.read_parameters(inverter_sn, 240, 127)

        results = await asyncio.gather(
            range1_task, range2_task, range3_task, return_exceptions=True
        )

        combined: dict[str, int | bool] = {}
        for result in results:
            if not isinstance(result, BaseException):
                combined.update(result.parameters)

        return combined

    # ============================================================================
    # Battery Current Control (Added in v0.3)
    # ============================================================================

    async def set_battery_charge_current(
        self,
        inverter_sn: str,
        amperes: int,
        *,
        validate_battery_limits: bool = True,
    ) -> SuccessResponse:
        """Set battery charge current limit.

        Controls the maximum current allowed to charge batteries.

        Common use cases:
        - Prevent inverter throttling during high solar production
        - Time-of-use optimization (reduce charge during peak rates)
        - Battery health management (gentle charging)
        - Weather-based automation (reduce on sunny days, maximize on cloudy)

        Power Calculation (48V nominal system):
        - 50A = ~2.4kW
        - 100A = ~4.8kW
        - 150A = ~7.2kW
        - 200A = ~9.6kW
        - 250A = ~12kW

        Args:
            inverter_sn: Inverter serial number
            amperes: Charge current limit (0-250 A)
            validate_battery_limits: Warn if value exceeds typical battery limits

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If amperes not in valid range (0-250 A)

        Warning:
            CRITICAL: Never exceed your battery's maximum charge current rating.
            Check battery manufacturer specifications before setting high values.
            Monitor battery temperature during high current operations.

        Example:
            >>> # Prevent throttling on sunny days (limit to ~4kW charge at 48V)
            >>> await client.control.set_battery_charge_current("1234567890", 80)
            SuccessResponse(success=True)

            >>> # Maximum charge on cloudy days
            >>> await client.control.set_battery_charge_current("1234567890", 200)
            SuccessResponse(success=True)
        """
        if not (0 <= amperes <= 250):
            raise ValueError(f"Battery charge current must be between 0-250 A, got {amperes}")

        if validate_battery_limits and amperes > 200:
            _LOGGER.warning(
                "Setting battery charge current to %d A. "
                "Ensure this does not exceed your battery's maximum rating. "
                "Typical limits: 200A for 10kWh, 150A for 7.5kWh, 100A for 5kWh.",
                amperes,
            )

        return await self.write_parameter(inverter_sn, "HOLD_LEAD_ACID_CHARGE_RATE", str(amperes))

    async def set_battery_discharge_current(
        self,
        inverter_sn: str,
        amperes: int,
        *,
        validate_battery_limits: bool = True,
    ) -> SuccessResponse:
        """Set battery discharge current limit.

        Controls the maximum current allowed to discharge from batteries.

        Common use cases:
        - Preserve battery capacity during grid outages
        - Extend battery lifespan (conservative discharge)
        - Emergency power management
        - Peak load management

        Args:
            inverter_sn: Inverter serial number
            amperes: Discharge current limit (0-250 A)
            validate_battery_limits: Warn if value exceeds typical battery limits

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If amperes not in valid range (0-250 A)

        Warning:
            Never exceed your battery's maximum discharge current rating.
            Check battery manufacturer specifications.

        Example:
            >>> # Conservative discharge for battery longevity
            >>> await client.control.set_battery_discharge_current("1234567890", 150)
            SuccessResponse(success=True)

            >>> # Minimal discharge during grid outage
            >>> await client.control.set_battery_discharge_current("1234567890", 50)
            SuccessResponse(success=True)
        """
        if not (0 <= amperes <= 250):
            raise ValueError(f"Battery discharge current must be between 0-250 A, got {amperes}")

        if validate_battery_limits and amperes > 200:
            _LOGGER.warning(
                "Setting battery discharge current to %d A. "
                "Ensure this does not exceed your battery's maximum rating.",
                amperes,
            )

        return await self.write_parameter(
            inverter_sn, "HOLD_LEAD_ACID_DISCHARGE_RATE", str(amperes)
        )

    async def get_battery_charge_current(self, inverter_sn: str) -> int:
        """Get current battery charge current limit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            int: Current charge current limit in Amperes (0-250 A)

        Raises:
            LuxpowerDeviceError: If the portal's answer lacks the setting

        Example:
            >>> current = await client.control.get_battery_charge_current("1234567890")
            >>> print(f"Charge limit: {current} A (~{current * 0.048:.1f} kW at 48V)")
            Charge limit: 200 A (~9.6 kW at 48V)
        """
        params = await self.read_device_parameters_ranges(inverter_sn)
        return int(self._require_parameter(params, "HOLD_LEAD_ACID_CHARGE_RATE"))

    async def get_battery_discharge_current(self, inverter_sn: str) -> int:
        """Get current battery discharge current limit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            int: Current discharge current limit in Amperes (0-250 A)

        Raises:
            LuxpowerDeviceError: If the portal's answer lacks the setting

        Example:
            >>> current = await client.control.get_battery_discharge_current("1234567890")
            >>> print(f"Discharge limit: {current} A")
            Discharge limit: 200 A
        """
        params = await self.read_device_parameters_ranges(inverter_sn)
        return int(self._require_parameter(params, "HOLD_LEAD_ACID_DISCHARGE_RATE"))

    # ============================================================================
    # System SOC Limit Controls
    # ============================================================================

    async def set_system_charge_soc_limit(
        self,
        inverter_sn: str,
        percent: int,
    ) -> SuccessResponse:
        """Set the system charge SOC limit.

        Controls the maximum State of Charge (SOC) percentage the battery will
        charge to during normal operation.

        Args:
            inverter_sn: Inverter serial number
            percent: Target SOC limit (0-101%)
                - 0-100: Stop charging when battery reaches this SOC
                - 101: Special value to enable top balancing (allows full charge
                       with cell balancing for lithium batteries)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If percent not in valid range (0-101)

        Note:
            Setting 101% enables top balancing mode, which allows the battery
            management system to fully charge and balance individual cells.
            This is recommended periodically for lithium battery health.

        Example:
            >>> # Limit charging to 90% for daily use (extends battery life)
            >>> await client.control.set_system_charge_soc_limit("1234567890", 90)
            SuccessResponse(success=True)

            >>> # Enable top balancing (charge to 100% with cell balancing)
            >>> await client.control.set_system_charge_soc_limit("1234567890", 101)
            SuccessResponse(success=True)
        """
        if not (0 <= percent <= 101):
            raise ValueError(
                f"System charge SOC limit must be between 0-101%, got {percent}. "
                "Use 101 for top balancing mode."
            )

        return await self.write_parameter(inverter_sn, "HOLD_SYSTEM_CHARGE_SOC_LIMIT", str(percent))

    async def get_system_charge_soc_limit(self, inverter_sn: str) -> int:
        """Get the current system charge SOC limit.

        Args:
            inverter_sn: Inverter serial number

        Returns:
            int: Current charge SOC limit (0-101%)
                - 0-100: Normal SOC limit
                - 101: Top balancing mode enabled

        Raises:
            LuxpowerDeviceError: If the portal's answer lacks the setting

        Example:
            >>> limit = await client.control.get_system_charge_soc_limit("1234567890")
            >>> if limit == 101:
            >>>     print("Top balancing enabled")
            >>> else:
            >>>     print(f"Charge limit: {limit}%")
        """
        params = await self.read_device_parameters_ranges(inverter_sn)
        return int(self._require_parameter(params, "HOLD_SYSTEM_CHARGE_SOC_LIMIT"))

    # ============================================================================
    # GridBOSS/MID Smart Port Controls
    # ============================================================================

    async def set_smart_port_mode(
        self,
        midbox_sn: str,
        port: int,
        mode: int,
    ) -> SuccessResponse:
        """Set a GridBOSS smart port mode.

         WARNING: This changes device configuration!

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)
            mode: Port mode (0=Off, 1=Smart Load, 2=AC Couple)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port or mode is out of range

        Example:
            >>> # Set Smart Port 1 to AC Couple
            >>> await client.control.set_smart_port_mode("1234567890", 1, 2)

            >>> # Disable Smart Port 2
            >>> await client.control.set_smart_port_mode("1234567890", 2, 0)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        if mode not in (0, 1, 2):
            raise ValueError(
                f"Smart port mode must be 0 (Off), 1 (Smart Load), or 2 (AC Couple), got {mode}"
            )

        return await self.control_bit_param(midbox_sn, f"BIT_MIDBOX_SP_MODE_{port}", mode)

    async def set_ac_couple_start_soc(
        self,
        midbox_sn: str,
        port: int,
        percent: int,
    ) -> SuccessResponse:
        """Set the AC Couple start SOC threshold for a smart port.

        When battery SOC drops below this threshold, the AC-coupled source
        on the specified port will be activated.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port or percent is out of range

        Example:
            >>> # Start AC Couple 1 when SOC drops below 20%
            >>> await client.control.set_ac_couple_start_soc("1234567890", 1, 20)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        if not (0 <= percent <= 100):
            raise ValueError(f"SOC percent must be 0-100, got {percent}")

        return await self.write_parameter(
            midbox_sn, f"MIDBOX_HOLD_AC_START_SOC_{port}", str(percent)
        )

    async def set_ac_couple_end_soc(
        self,
        midbox_sn: str,
        port: int,
        percent: int,
    ) -> SuccessResponse:
        """Set the AC Couple end SOC threshold for a smart port.

        When battery SOC rises above this threshold, the AC-coupled source
        on the specified port will be deactivated.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port or percent is out of range

        Example:
            >>> # Stop AC Couple 1 when SOC reaches 95%
            >>> await client.control.set_ac_couple_end_soc("1234567890", 1, 95)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        if not (0 <= percent <= 100):
            raise ValueError(f"SOC percent must be 0-100, got {percent}")

        return await self.write_parameter(midbox_sn, f"MIDBOX_HOLD_AC_END_SOC_{port}", str(percent))

    async def set_smart_load_start_soc(
        self,
        midbox_sn: str,
        port: int,
        percent: int,
    ) -> SuccessResponse:
        """Set the Smart Load start SOC threshold for a smart port.

        When battery SOC rises above this threshold, the smart load
        on the specified port will be activated.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port or percent is out of range

        Example:
            >>> # Enable Smart Load 1 when SOC exceeds 80%
            >>> await client.control.set_smart_load_start_soc("1234567890", 1, 80)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        if not (0 <= percent <= 100):
            raise ValueError(f"SOC percent must be 0-100, got {percent}")

        return await self.write_parameter(
            midbox_sn, f"MIDBOX_HOLD_SL_START_SOC_{port}", str(percent)
        )

    async def set_smart_load_end_soc(
        self,
        midbox_sn: str,
        port: int,
        percent: int,
    ) -> SuccessResponse:
        """Set the Smart Load end SOC threshold for a smart port.

        When battery SOC drops below this threshold, the smart load
        on the specified port will be deactivated.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)
            percent: SOC percentage threshold (0-100)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port or percent is out of range

        Example:
            >>> # Disable Smart Load 1 when SOC drops below 50%
            >>> await client.control.set_smart_load_end_soc("1234567890", 1, 50)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        if not (0 <= percent <= 100):
            raise ValueError(f"SOC percent must be 0-100, got {percent}")

        return await self.write_parameter(midbox_sn, f"MIDBOX_HOLD_SL_END_SOC_{port}", str(percent))

    async def enable_smart_load(
        self,
        midbox_sn: str,
        port: int,
    ) -> SuccessResponse:
        """Enable a smart load on the specified port.

        This uses the functionControl endpoint to set FUNC_SMART_LOAD_EN_{n}.
        The port must already be configured as Smart Load mode via
        set_smart_port_mode().

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port is out of range

        Example:
            >>> await client.control.enable_smart_load("1234567890", 3)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        return await self.control_function(midbox_sn, f"FUNC_SMART_LOAD_EN_{port}", True)

    async def disable_smart_load(
        self,
        midbox_sn: str,
        port: int,
    ) -> SuccessResponse:
        """Disable a smart load on the specified port.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port is out of range

        Example:
            >>> await client.control.disable_smart_load("1234567890", 3)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        return await self.control_function(midbox_sn, f"FUNC_SMART_LOAD_EN_{port}", False)

    async def enable_ac_couple(
        self,
        midbox_sn: str,
        port: int,
    ) -> SuccessResponse:
        """Enable AC coupling on the specified port.

        This uses the functionControl endpoint to set FUNC_AC_COUPLE_EN_{n}.
        The port must already be configured as AC Couple mode via
        set_smart_port_mode().

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port is out of range

        Example:
            >>> await client.control.enable_ac_couple("1234567890", 1)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        return await self.control_function(midbox_sn, f"FUNC_AC_COUPLE_EN_{port}", True)

    async def disable_ac_couple(
        self,
        midbox_sn: str,
        port: int,
    ) -> SuccessResponse:
        """Disable AC coupling on the specified port.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port is out of range

        Example:
            >>> await client.control.disable_ac_couple("1234567890", 1)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        return await self.control_function(midbox_sn, f"FUNC_AC_COUPLE_EN_{port}", False)

    async def set_smart_load_grid_on(
        self,
        midbox_sn: str,
        port: int,
        enable: bool,
    ) -> SuccessResponse:
        """Set whether a smart load stays powered when grid is available.

        Args:
            midbox_sn: GridBOSS/MID device serial number
            port: Smart port number (1-4)
            enable: True to keep load on when grid is up

        Returns:
            SuccessResponse: Operation result

        Raises:
            ValueError: If port is out of range

        Example:
            >>> await client.control.set_smart_load_grid_on("1234567890", 2, True)
        """
        if port not in (1, 2, 3, 4):
            raise ValueError(f"Smart port must be 1-4, got {port}")
        return await self.control_function(midbox_sn, f"FUNC_SMART_LOAD_GRID_ON_{port}", enable)
