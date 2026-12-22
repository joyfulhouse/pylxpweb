"""HTTP transport implementation.

This module provides the HTTPTransport class that wraps the existing
LuxpowerClient for cloud API communication.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any

from pylxpweb.device_kind import check_parameters_fit, device_kind_from_portal_parameters
from pylxpweb.exceptions import (
    LuxpowerAPIError,
    LuxpowerAuthError,
    LuxpowerConnectionError,
    LuxpowerDeviceError,
)

from .capabilities import HTTP_CAPABILITIES, TransportCapabilities
from .data import BatteryBankData, BatteryData, InverterEnergyData, InverterRuntimeData
from .exceptions import (
    TransportConnectionError,
    TransportReadError,
    TransportTimeoutError,
    TransportWriteError,
)
from .protocol import BaseTransport

if TYPE_CHECKING:
    from pylxpweb import LuxpowerClient

_LOGGER = logging.getLogger(__name__)


class HTTPTransport(BaseTransport):
    """HTTP transport using cloud API via LuxpowerClient.

    This transport wraps the existing LuxpowerClient to provide
    the standard InverterTransport interface.

    Example:
        async with LuxpowerClient(username, password) as client:
            transport = HTTPTransport(client, serial="CE12345678")
            await transport.connect()

            runtime = await transport.read_runtime()
            print(f"PV Power: {runtime.pv_total_power}W")
    """

    def __init__(self, client: LuxpowerClient, serial: str) -> None:
        """Initialize HTTP transport.

        Args:
            client: Connected LuxpowerClient instance
            serial: Inverter serial number
        """
        super().__init__(serial)
        self._client = client
        # Cache batParallelNum from runtime for accurate battery count
        # getBatteryInfo.totalNumber returns 0 when CAN bus BMS communication fails
        # but batParallelNum from runtime is always correct
        self._cached_bat_parallel_num: int | None = None

    @property
    def capabilities(self) -> TransportCapabilities:
        """Get HTTP transport capabilities."""
        return HTTP_CAPABILITIES

    async def connect(self) -> None:
        """Verify connection to cloud API.

        The LuxpowerClient handles actual authentication.
        This method ensures the client session is valid.

        Raises:
            TransportConnectionError: If client not authenticated
        """
        try:
            # Ensure client is authenticated - login() handles session management
            await self._client.login()
        except LuxpowerAuthError as err:
            _LOGGER.error("Authentication failed for %s: %s", self._serial, err)
            raise TransportConnectionError(f"Authentication failed for cloud API: {err}") from err
        except (TimeoutError, LuxpowerConnectionError, OSError) as err:
            _LOGGER.error("Connection failed for %s: %s", self._serial, err)
            raise TransportConnectionError(f"Failed to connect to cloud API: {err}") from err

        self._connected = True
        _LOGGER.debug("HTTP transport connected for %s", self._serial)

    async def disconnect(self) -> None:
        """Mark transport as disconnected.

        Note: Does not close the LuxpowerClient session, as it may be
        shared across multiple transports.
        """
        self._connected = False
        _LOGGER.debug("HTTP transport disconnected for %s", self._serial)

    async def read_runtime(self) -> InverterRuntimeData:
        """Read runtime data via HTTP API.

        Returns:
            Runtime data with all values properly scaled

        Raises:
            TransportReadError: If API call fails
            TransportTimeoutError: If request times out
        """
        self._ensure_connected()

        try:
            runtime = await self._client.api.devices.get_inverter_runtime(self._serial)
            # Cache batParallelNum for use in read_battery()
            # This is more reliable than getBatteryInfo.totalNumber which can be 0
            # when CAN bus communication with battery BMS isn't established
            if runtime.batParallelNum is not None:
                with contextlib.suppress(ValueError, TypeError):
                    self._cached_bat_parallel_num = int(runtime.batParallelNum)
            return InverterRuntimeData.from_http_response(runtime)
        except TimeoutError as err:
            _LOGGER.error("Timeout reading runtime data for %s", self._serial)
            raise TransportTimeoutError(f"Timeout reading runtime data for {self._serial}") from err
        except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
            _LOGGER.error("Failed to read runtime data for %s: %s", self._serial, err)
            raise TransportReadError(
                f"Failed to read runtime data for {self._serial}: {err}"
            ) from err

    async def read_energy(self) -> InverterEnergyData:
        """Read energy statistics via HTTP API.

        Returns:
            Energy data with all values in kWh

        Raises:
            TransportReadError: If API call fails
            TransportTimeoutError: If request times out
        """
        self._ensure_connected()

        try:
            energy = await self._client.api.devices.get_inverter_energy(self._serial)
            return InverterEnergyData.from_http_response(energy)
        except TimeoutError as err:
            _LOGGER.error("Timeout reading energy data for %s", self._serial)
            raise TransportTimeoutError(f"Timeout reading energy data for {self._serial}") from err
        except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
            _LOGGER.error("Failed to read energy data for %s: %s", self._serial, err)
            raise TransportReadError(
                f"Failed to read energy data for {self._serial}: {err}"
            ) from err

    async def read_battery(self) -> BatteryBankData | None:
        """Read battery information via HTTP API.

        Returns:
            Battery bank data if batteries present, None otherwise

        Raises:
            TransportReadError: If API call fails
        """
        self._ensure_connected()

        try:
            battery_info = await self._client.api.devices.get_battery_info(self._serial)

            if battery_info is None:
                return None

            # Import scaling here to avoid circular imports
            from pylxpweb.constants.scaling import ScaleFactor, apply_scale

            # Build individual battery data from batteryArray
            batteries: list[BatteryData] = []
            if battery_info.batteryArray:
                for bat in battery_info.batteryArray:
                    # BatteryModule fields: batIndex, batterySn, totalVoltage, current, etc.
                    batteries.append(
                        BatteryData(
                            battery_index=bat.batIndex,
                            serial_number=bat.batterySn or "",
                            # totalVoltage needs /100 scaling
                            voltage=apply_scale(bat.totalVoltage, ScaleFactor.SCALE_100),
                            # current needs /10 scaling (not /100!)
                            current=apply_scale(bat.current, ScaleFactor.SCALE_10),
                            soc=bat.soc,
                            # 0 = not reported; surface None, never a
                            # fabricated 100 (#309)
                            soh=bat.soh if bat.soh else None,
                            # Temperatures: batMaxCellTemp/batMinCellTemp are /10
                            temperature=apply_scale(bat.batMaxCellTemp, ScaleFactor.SCALE_10),
                            max_capacity=float(bat.currentFullCapacity or 0),
                            current_capacity=(
                                float(bat.currentRemainCapacity)
                                if bat.currentRemainCapacity is not None
                                else None
                            ),
                            cycle_count=bat.cycleCnt or 0,
                            # Cell voltage extremes: /1000 scaling
                            min_cell_voltage=apply_scale(
                                bat.batMinCellVoltage, ScaleFactor.SCALE_1000
                            ),
                            max_cell_voltage=apply_scale(
                                bat.batMaxCellVoltage, ScaleFactor.SCALE_1000
                            ),
                            # BatteryModule doesn't have status/fault/warning codes
                        )
                    )

            # Build aggregate bank data from BatteryInfo header
            # BatteryInfo fields: vBat (/10), soc, pCharge, pDisCharge, etc.
            #
            # Battery count priority:
            # 1. _cached_bat_parallel_num from runtime (most reliable for LXP-EU devices)
            # 2. battery_info.totalNumber (can be 0 if CAN bus BMS communication fails)
            # 3. len(batteries) as fallback
            battery_count: int | None = None
            if self._cached_bat_parallel_num is not None and self._cached_bat_parallel_num > 0:
                battery_count = self._cached_bat_parallel_num
            elif battery_info.totalNumber is not None and battery_info.totalNumber > 0:
                battery_count = battery_info.totalNumber
            elif batteries:
                battery_count = len(batteries)

            return BatteryBankData(
                # The cloud omits vBat/soc/pCharge/pDisCharge for an offline
                # battery — keep them None rather than scaling None or collapsing
                # to a fake 0 reading (unavailable != 0%/0W) (eg4_web_monitor#256).
                voltage=(
                    apply_scale(battery_info.vBat, ScaleFactor.SCALE_10)
                    if battery_info.vBat is not None
                    else None
                ),
                soc=battery_info.soc,
                charge_power=(
                    float(battery_info.pCharge) if battery_info.pCharge is not None else None
                ),
                discharge_power=(
                    float(battery_info.pDisCharge) if battery_info.pDisCharge is not None else None
                ),
                max_capacity=float(battery_info.maxBatteryCharge or 0),
                current_capacity=float(battery_info.currentBatteryCharge or 0),
                battery_count=battery_count,
                batteries=batteries,
                # Note: BatteryInfo doesn't have soh, temperature, current, status codes
            )

        except TimeoutError as err:
            _LOGGER.error("Timeout reading battery data for %s", self._serial)
            raise TransportTimeoutError(f"Timeout reading battery data for {self._serial}") from err
        except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
            _LOGGER.error("Failed to read battery data for %s: %s", self._serial, err)
            raise TransportReadError(
                f"Failed to read battery data for {self._serial}: {err}"
            ) from err

    async def read_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[int, int]:
        """Read configuration parameters via HTTP API.

        Args:
            start_address: Starting register address
            count: Number of registers to read (max 127)

        Returns:
            Dict mapping register address to raw integer value

        Raises:
            TransportReadError: If API call fails
            TransportTimeoutError: If request times out
        """
        self._ensure_connected()

        try:
            response = await self._client.api.control.read_parameters(
                self._serial,
                start_register=start_address,
                point_number=min(count, 127),  # API limit
            )

            # ParameterReadResponse has a .parameters property that extracts
            # the register values as a dict (excluding metadata fields)
            params = response.parameters
            self._note_device_kind(device_kind_from_portal_parameters(params))

            # Convert response to address -> value dict
            # The API returns parameter names, we need to map back to addresses
            result: dict[int, int] = {}
            for key, value in params.items():
                try:
                    # Try to extract register address from various formats
                    if isinstance(value, int):
                        # Value is the register value, key might be the address
                        if key.isdigit():
                            result[int(key)] = value
                        else:
                            # Key is parameter name, need reverse lookup
                            # For now, skip named parameters (they need mapping)
                            _LOGGER.debug(
                                "Skipping named parameter %s=%s (address lookup not implemented)",
                                key,
                                value,
                            )
                    elif isinstance(value, (str, float)) and key.isdigit():
                        result[int(key)] = int(float(value))
                    else:
                        _LOGGER.debug(
                            "Skipping parameter with unexpected format: key=%s, value=%s (type=%s)",
                            key,
                            value,
                            type(value).__name__,
                        )
                except (ValueError, TypeError) as err:
                    _LOGGER.warning(
                        "Failed to parse parameter %s=%s: %s",
                        key,
                        value,
                        err,
                    )
                    continue

            return result

        except TimeoutError as err:
            _LOGGER.error("Timeout reading parameters for %s", self._serial)
            raise TransportTimeoutError(f"Timeout reading parameters for {self._serial}") from err
        except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
            _LOGGER.error("Failed to read parameters for %s: %s", self._serial, err)
            raise TransportReadError(
                f"Failed to read parameters for {self._serial}: {err}"
            ) from err

    async def write_parameters(
        self,
        parameters: dict[int, int],
    ) -> bool:
        """Write configuration parameters via HTTP API.

        Args:
            parameters: Dict mapping register address to value to write

        Returns:
            True if write succeeded

        Raises:
            TransportWriteError: If API call fails
            TransportTimeoutError: If request times out
        """
        self._ensure_connected()

        try:
            # Use the batch write_parameters method which takes dict[int, int]
            result = await self._client.api.control.write_parameters(
                self._serial,
                parameters=parameters,
            )
            if not result.success:
                raise TransportWriteError(
                    f"Cloud rejected parameter write for {self._serial}: "
                    f"{result.message or 'success=false'}"
                )
            return True

        except TimeoutError as err:
            _LOGGER.error("Timeout writing parameters for %s", self._serial)
            raise TransportTimeoutError(f"Timeout writing parameters for {self._serial}") from err
        except ValueError as err:
            # write_parameters raises ValueError for bitfield/unmapped
            # registers (no cloud parameter name to write) — surface it under
            # the transport error contract like every other write failure.
            _LOGGER.error("Cannot write parameters for %s: %s", self._serial, err)
            raise TransportWriteError(f"Cannot write parameters for {self._serial}: {err}") from err
        except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
            _LOGGER.error("Failed to write parameters for %s: %s", self._serial, err)
            raise TransportWriteError(
                f"Failed to write parameters for {self._serial}: {err}"
            ) from err

    async def read_named_parameters(
        self,
        start_address: int,
        count: int,
    ) -> dict[str, Any]:
        """Read configuration parameters as named key-value pairs.

        This HTTP implementation is optimized to use the server's named
        parameter responses directly, avoiding the need for local mapping.

        Args:
            start_address: Starting register address
            count: Number of registers to read (max 127)

        Returns:
            Dict mapping parameter name to value. The EG4 server returns
            parameter names like "FUNC_EPS_EN", "HOLD_AC_CHARGE_POWER_CMD", etc.

        Raises:
            TransportReadError: If API call fails
            TransportTimeoutError: If request times out
        """
        self._ensure_connected()

        try:
            response = await self._client.api.control.read_parameters(
                self._serial,
                start_register=start_address,
                point_number=min(count, 127),
            )

            # Return the server's named parameters directly
            # The .parameters property excludes metadata fields
            params = dict(response.parameters)
            self._note_device_kind(device_kind_from_portal_parameters(params))
            return params

        except TimeoutError as err:
            _LOGGER.error("Timeout reading named parameters for %s", self._serial)
            raise TransportTimeoutError(
                f"Timeout reading named parameters for {self._serial}"
            ) from err
        except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
            _LOGGER.error("Failed to read named parameters for %s: %s", self._serial, err)
            raise TransportReadError(
                f"Failed to read named parameters for {self._serial}: {err}"
            ) from err

    async def write_named_parameters(
        self,
        parameters: dict[str, Any],
    ) -> bool:
        """Write configuration parameters as named key-value pairs.

        This HTTP implementation sends each name directly to the cloud's
        function or value endpoint, avoiding a raw-register read-modify-write.

        Multi-key writes are NOT atomic here: each name is a separate cloud
        call, applied in iteration order, so a failure part-way leaves the
        earlier keys already applied on the device. This differs from the local
        transports, which batch the keys sharing a register into one frame.
        Every current caller passes a single key.

        Args:
            parameters: Dict mapping parameter name to value. Boolean values
                use the function-control API; all other values use the named
                parameter API and are serialized as strings.

        Returns:
            True when every named write succeeds.

        Raises:
            TransportWriteError: If the API rejects or fails a write.
            TransportTimeoutError: If a write times out.
            WrongDeviceKindError: If a name belongs only to the other kind of
                device (inverter or GridBOSS) and the kind of this one is known.
                Direct calls to ``client.api.control`` are not checked.
        """
        self._ensure_connected()
        check_parameters_fit(self.device_kind, parameters)

        for name, value in parameters.items():
            try:
                if isinstance(value, bool):
                    result = await self._client.api.control.control_function(
                        self._serial, name, value
                    )
                else:
                    result = await self._client.api.control.write_parameter(
                        self._serial, name, str(value)
                    )

                if not result.success:
                    raise TransportWriteError(
                        f"Cloud rejected named parameter write for {self._serial} "
                        f"parameter {name}: {result.message or 'success=false'}"
                    )
            except TimeoutError as err:
                _LOGGER.error("Timeout writing named parameter %s for %s", name, self._serial)
                raise TransportTimeoutError(
                    f"Timeout writing named parameter {name} for {self._serial}"
                ) from err
            except ValueError as err:
                _LOGGER.error(
                    "Cannot write named parameter %s for %s: %s",
                    name,
                    self._serial,
                    err,
                )
                raise TransportWriteError(
                    f"Cannot write named parameter {name} for {self._serial}: {err}"
                ) from err
            except (LuxpowerAPIError, LuxpowerDeviceError, LuxpowerConnectionError) as err:
                _LOGGER.error(
                    "Failed to write named parameter %s for %s: %s",
                    name,
                    self._serial,
                    err,
                )
                raise TransportWriteError(
                    f"Failed to write named parameter {name} for {self._serial}: {err}"
                ) from err

        return True
