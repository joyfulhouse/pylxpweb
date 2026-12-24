"""Hybrid inverter implementation for grid-tied models with battery storage.

This module provides the HybridInverter class for hybrid inverters that support:
- AC charging from grid
- Forced charge/discharge
- EPS (backup) mode
- Time-of-use scheduling
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pylxpweb._portal_scale import portal_divisor
from pylxpweb.constants import ScheduleType
from pylxpweb.exceptions import LuxpowerDeviceError
from pylxpweb.models import BatteryControlMode

from ._features import InverterFamily, InverterFeatures
from .generic import GenericInverter

if TYPE_CHECKING:
    from pylxpweb.models import SuccessResponse


# HOLD_AC_CHARGE_END_BATTERY_SOC, the AC charge stop on the 12000XP and 6000XP
_OFFGRID_AC_CHARGE_STOP_SOC = 161


def _number(value: Any) -> float | None:
    """Return a portal value, often a string, as a number, or None without one."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _whole(value: float | None) -> int | None:
    """Return a percentage as an int, or None if it could not be read."""
    return None if value is None else int(value)


class HybridInverter(GenericInverter):
    """Hybrid inverter with grid-tied and battery backup capabilities.

    Extends GenericInverter with hybrid-specific controls:
    - AC charging from grid
    - Forced charge/discharge
    - EPS/backup mode enable/disable
    - Time-based charge/discharge scheduling

    Suitable for models: FlexBOSS21, FlexBOSS18, 18KPV, 12KPV

    Example:
        ```python
        inverter = HybridInverter(
            client=client,
            serial_number="1234567890",
            model="18KPV"
        )

        # Enable AC charging at 5 kW (raw 50) up to 100% SOC
        await inverter.set_ac_charge(enabled=True, power_percent=50, soc_limit=100)

        # Enable EPS backup mode
        await inverter.set_eps_enabled(True)

        # Set forced charge
        await inverter.set_forced_charge(True)
        ```
    """

    # ============================================================================
    # Hybrid-Specific Control Operations
    # ============================================================================

    def _raw_steps_per_unit(self, register: int) -> int | None:
        """Return how many raw steps make one unit of the portal's value.

        None means the unit of this register is not known for the model, so a
        raw word cannot be turned into the value the portal would show. The
        evidence for registers 66 and 74 is in docs/registers/FAMILIES.md.
        """
        if register == 66 and self.model_family == InverterFamily.EG4_OFFGRID:
            return 1  # the portal shows the raw number
        if register in (66, 74):
            return 10 if self.model_family == InverterFamily.EG4_HYBRID else None
        return portal_divisor(register)

    async def _ac_charge_stop_register(self) -> int | None:
        """Return the register that stops AC charging by SOC on this model.

        Off-grid models use 161, and 67 does nothing there. That is traced in the
        firmware of type codes 54 and 38; for 2102 it follows from its values
        (docs/registers/FAMILIES.md). The other models use 67.

        Before :meth:`detect_features`, this reads the type code (register 19).
        None means the answer lacked it, so the model is not known.
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_SOC_LIMIT

        family = self.model_family
        if family == InverterFamily.UNKNOWN and not self._features_detected:
            answer = await self.read_parameters(19, 1)
            code = _number(
                answer.get("HOLD_DEVICE_TYPE_CODE" if self._transport is None else "reg_19")
            )
            if code is None:
                return None
            family = InverterFeatures.from_device_type_code(int(code)).model_family
        if family == InverterFamily.EG4_OFFGRID:
            return _OFFGRID_AC_CHARGE_STOP_SOC
        return HOLD_AC_CHARGE_SOC_LIMIT

    def _settings_from(
        self, params: dict[str, Any], registers: tuple[int, ...]
    ) -> dict[int, float | None]:
        """Pick value registers out of a :meth:`read_parameters` answer.

        Both routes give the portal's units. A register that the answer lacks,
        or whose unit is unknown for this model, is None and never 0.
        """
        values: dict[int, float | None] = {}
        for register in registers:
            if self._transport is None:
                values[register] = _number(params.get(self._cloud_param_key(register)))
                continue
            raw = params.get(f"reg_{register}")
            steps = self._raw_steps_per_unit(register)
            values[register] = None if raw is None or steps is None else raw / steps
        return values

    async def get_ac_charge_settings(self) -> dict[str, int | float | bool | None]:
        """Get AC charge configuration.

        Returns:
            Dictionary with:
            - enabled: AC charge function enabled
            - power_percent: Register 66 as the portal shows it: kW on EG4
              hybrids despite the name, another unit off-grid. None if it was
              not in the answer, or with a local transport if the unit is not
              known for this model
            - soc_limit: Target SOC (0-101%; 101 = never stop), or None if it
              or the type code was not in the answer. Register 161 on off-grid
              models, 67 on others. Before :meth:`detect_features`, each call
              also reads the type code (register 19)
            - schedule1_enabled: Deprecated, see below
            - schedule2_enabled: Deprecated, see below

        .. deprecated:: 0.10.0
            ``schedule1_enabled`` and ``schedule2_enabled`` do not say whether a
            schedule is on. With a local transport they are always False. In
            cloud mode each one is ``bool(value)`` of the portal's
            ``HOLD_AC_CHARGE_ENABLE_1`` or ``HOLD_AC_CHARGE_ENABLE_2``, or False
            if that key is missing; even the string ``"0"`` gives True. Do not
            use them; a later release will remove them. The registers those keys
            were assigned to, 72 and 73, hold the start and end time of AC
            charge window 3.

        Example:
            >>> settings = await inverter.get_ac_charge_settings()
            >>> settings
            {
                'enabled': True,
                'power_percent': 5,
                'soc_limit': 100,
                'schedule1_enabled': True,
                'schedule2_enabled': False
            }
        """
        from pylxpweb.constants import (
            FUNC_EN_BIT_AC_CHARGE_EN,
            FUNC_EN_REGISTER,
            HOLD_AC_CHARGE_POWER_CMD,
        )

        # Read the AC charge enable bit via the transport/cloud-aware helper:
        # the raw "reg_21" key shape exists only on the local transport path —
        # cloud reads return named booleans (FUNC_AC_CHARGE), so the old raw
        # lookup read enabled=False on every cloud call (post-beta.1 scan).
        ac_charge_enabled = await self._get_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_AC_CHARGE_EN)

        # Read AC charge parameters
        ac_params = await self.read_parameters(HOLD_AC_CHARGE_POWER_CMD, 8)
        power = self._settings_from(ac_params, (HOLD_AC_CHARGE_POWER_CMD,))
        stop_register = await self._ac_charge_stop_register()
        stop = None
        if stop_register is not None:
            stop_params = ac_params
            if stop_register >= HOLD_AC_CHARGE_POWER_CMD + 8:
                stop_params = await self.read_parameters(stop_register, 1)
            stop = self._settings_from(stop_params, (stop_register,))[stop_register]

        return {
            "enabled": ac_charge_enabled,
            "power_percent": power[HOLD_AC_CHARGE_POWER_CMD],
            "soc_limit": _whole(stop),
            # Deprecated: always False with a local transport, whose keys are "reg_N".
            "schedule1_enabled": bool(ac_params.get("HOLD_AC_CHARGE_ENABLE_1", 0)),
            "schedule2_enabled": bool(ac_params.get("HOLD_AC_CHARGE_ENABLE_2", 0)),
        }

    async def set_ac_charge(
        self, enabled: bool, power_percent: int | None = None, soc_limit: int | None = None
    ) -> bool:
        """Configure AC charging from grid.

        Args:
            enabled: Enable AC charging
            power_percent: Raw value for register 66 (0-100), optional. Not a
                percentage on EG4 hybrids: 50 is 5 kW there
            soc_limit: Target SOC percentage (0-101), optional. 101 = never
                stop AC charging (used for battery cell balancing).

        Returns:
            True if successful; in cloud mode, False if the API rejected a write

        Raises:
            ValueError: If power_percent or soc_limit is out of range.
            LuxpowerDeviceError: In transport mode, if a Modbus write fails
                (consistent with the other register-bit control operations).

        Example:
            >>> # Enable AC charge at 5 kW (raw 50) to 100% SOC
            >>> await inverter.set_ac_charge(True, power_percent=50, soc_limit=100)
            True

            >>> # Disable AC charge
            >>> await inverter.set_ac_charge(False)
            True
        """
        from pylxpweb.constants import (
            FUNC_EN_BIT_AC_CHARGE_EN,
            FUNC_EN_REGISTER,
            HOLD_AC_CHARGE_POWER_CMD,
            HOLD_AC_CHARGE_SOC_LIMIT,
        )

        # Validate parameters first (before any API calls)
        if power_percent is not None and not 0 <= power_percent <= 100:
            raise ValueError("power_percent must be between 0 and 100")

        if soc_limit is not None and not 0 <= soc_limit <= 101:
            raise ValueError("soc_limit must be between 0 and 101")

        # Toggle the AC-charge enable via the named FUNC_AC_CHARGE bit: the
        # transport does an atomic reg-21 read-modify-write, the cloud applies
        # the bit server-side via control_function. The old raw reg-21 write was
        # rejected by the cloud (reg 21 is a bitfield), silently no-opping.
        # The falsy guard is live only on the cloud route, which returns
        # False when the API rejects the write; the transport route now
        # returns True or raises. Kept so a cloud rejection still short-
        # circuits before the value writes below.
        if not await self._set_modbus_register_bit(
            FUNC_EN_REGISTER, FUNC_EN_BIT_AC_CHARGE_EN, enabled
        ):
            return False

        # _set_modbus_register_bit already invalidated on both routes; this
        # re-invalidation is redundant but harmless (the generation counter is
        # an ordering token, not a write count) and is kept as a local
        # guarantee that a value-write failure below cannot leave
        # refresh(include_parameters=True) serving a stale reg-21.
        self._invalidate_parameters_cache()

        # Power and SOC limit are value registers; write them by address so the
        # cloud path resolves the named param + scaling (behaviour unchanged).
        for register, value in (
            (HOLD_AC_CHARGE_POWER_CMD, power_percent),
            (HOLD_AC_CHARGE_SOC_LIMIT, soc_limit),
        ):
            if value is None:
                continue
            if not await self._write_modbus_register(register, value):
                return False

        return True

    async def set_eps_enabled(self, enabled: bool) -> bool:
        """Enable or disable EPS (backup/off-grid) mode.

        Args:
            enabled: True to enable EPS mode, False to disable

        Returns:
            True if successful

        Example:
            >>> await inverter.set_eps_enabled(True)
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_EPS_EN, FUNC_EN_REGISTER

        return await self._set_modbus_register_bit(FUNC_EN_REGISTER, FUNC_EN_BIT_EPS_EN, enabled)

    async def set_forced_charge(self, enabled: bool) -> bool:
        """Enable or disable forced charge mode.

        Forces inverter to charge batteries regardless of time schedule.

        Args:
            enabled: True to enable forced charge, False to disable

        Returns:
            True if successful

        Example:
            >>> await inverter.set_forced_charge(True)
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_FORCED_CHG_EN, FUNC_EN_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_EN_REGISTER, FUNC_EN_BIT_FORCED_CHG_EN, enabled
        )

    async def set_forced_discharge(self, enabled: bool) -> bool:
        """Enable or disable forced discharge mode.

        Forces inverter to discharge batteries regardless of time schedule.

        Args:
            enabled: True to enable forced discharge, False to disable

        Returns:
            True if successful

        Example:
            >>> await inverter.set_forced_discharge(True)
            True
        """
        from pylxpweb.constants import FUNC_EN_BIT_FORCED_DISCHG_EN, FUNC_EN_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_EN_REGISTER, FUNC_EN_BIT_FORCED_DISCHG_EN, enabled
        )

    async def get_charge_discharge_power(self) -> dict[str, float | None]:
        """Get AC charge and forced/PV charge power settings.

        Both values are as the portal shows them: in kW on EG4 hybrids, not
        percentages. The ``*_percent`` dict keys are a legacy misnomer kept for
        backward compatibility.

        Returns:
            Dictionary with the values below. A value is None if it was not in
            the answer, or with a local transport if its unit is not known for
            this model (docs/registers/FAMILIES.md):
            - charge_power_percent: AC charge power (reg 66)
            - forced_charge_power_percent: Forced/PV charge power (reg 74)

        Example:
            >>> settings = await inverter.get_charge_discharge_power()
            >>> settings
            {'charge_power_percent': 12.0, 'forced_charge_power_percent': 2.0}
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_POWER_CMD, HOLD_FORCED_CHG_POWER_CMD

        values = self._settings_from(
            await self.read_parameters(HOLD_AC_CHARGE_POWER_CMD, 9),
            (HOLD_AC_CHARGE_POWER_CMD, HOLD_FORCED_CHG_POWER_CMD),
        )

        return {
            "charge_power_percent": values[HOLD_AC_CHARGE_POWER_CMD],
            "forced_charge_power_percent": values[HOLD_FORCED_CHG_POWER_CMD],
        }

    async def set_forced_charge_power(self, power_100w: int) -> bool:
        """Set forced charge (PV charge priority) power limit.

        Register 74 stores RAW 100W units (0-150 = 0-15 kW), not a percentage
        — same encoding as AC charge power (reg 66). e.g. ``20`` -> 2.0 kW.

        Args:
            power_100w: Forced charge power in 100W units (0-150 = 0-15 kW).

        Returns:
            True if successful

        Example:
            >>> await inverter.set_forced_charge_power(20)  # 2.0 kW
            True
        """
        from pylxpweb.constants import HOLD_FORCED_CHG_POWER_CMD

        if not 0 <= power_100w <= 150:
            raise ValueError("power_100w must be between 0 and 150 (0-15 kW)")

        return await self.write_parameters({HOLD_FORCED_CHG_POWER_CMD: power_100w})

    # ============================================================================
    # Working Mode Time Schedule Operations (Generic + Type-Specific)
    # ============================================================================
    # Each mode supports 3 time periods (0, 1, 2).
    # Registers use packed time format: value = (hour & 0xFF) | ((minute & 0xFF) << 8)
    # Source: EG4-18KPV-12LV Modbus Protocol specification

    async def _set_schedule(
        self,
        schedule_type: ScheduleType,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set a time period schedule (generic helper, transport or cloud).

        Args:
            schedule_type: Which schedule to set
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range

        Note:
            Local (Modbus) mode writes the packed-time registers directly via
            FC06.  Cloud mode has no raw ``reg_<n>`` schedule write — the API
            models schedules as named per-field params
            (``{cloud_prefix}_START_HOUR`` etc.), the same convention the cloud
            getter reads back (PR #205).  Writing a packed-time value to a raw
            register address would not round-trip through the named getter, so
            the cloud path delegates to the tested cloud setter, mirroring
            :meth:`_get_schedule`'s cloud delegation.
        """
        from pylxpweb.constants import SCHEDULE_CONFIGS, pack_time

        config = SCHEDULE_CONFIGS[schedule_type]
        if not 0 <= period < config.periods:
            raise ValueError(f"period must be 0-{config.periods - 1}, got {period}")

        if self._transport is None:
            if self._client is None:
                raise LuxpowerDeviceError(
                    "Setting a schedule requires a transport or a cloud client"
                )
            response = await self._cloud.api.control._set_schedule(
                self.serial_number,
                schedule_type,
                period,
                start_hour,
                start_minute,
                end_hour,
                end_minute,
            )
            return response.success

        base_reg = config.base_register
        start_reg = base_reg + (period * 2)
        end_reg = start_reg + 1

        # Write each register individually — inverter rejects FC16 (write
        # multiple) for schedule registers, only FC06 (write single) works.
        # write_parameters returns False (rather than raising) on failure, so
        # check the start write before touching the end register to avoid a
        # half-applied window, and surface either failure to the caller.
        if not await self.write_parameters({start_reg: pack_time(start_hour, start_minute)}):
            return False
        return await self.write_parameters({end_reg: pack_time(end_hour, end_minute)})

    async def _get_schedule(self, schedule_type: ScheduleType, period: int) -> dict[str, int]:
        """Read a time period schedule (generic helper, transport or cloud).

        Args:
            schedule_type: Which schedule to read
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Note:
            Local (Modbus) mode reads the packed-time registers directly. Cloud
            mode has no ``reg_<n>`` keys — the API returns named schedule params
            (``{cloud_prefix}_START_HOUR`` etc.), so it delegates to the cloud
            endpoint getter, which mirrors the cloud setter's named-field
            convention.
        """
        from pylxpweb.constants import SCHEDULE_CONFIGS, unpack_time

        config = SCHEDULE_CONFIGS[schedule_type]
        if not 0 <= period < config.periods:
            raise ValueError(f"period must be 0-{config.periods - 1}, got {period}")

        if self._transport is None:
            if self._client is None:
                raise LuxpowerDeviceError(
                    "Reading a schedule requires a transport or a cloud client"
                )
            return await self._cloud.api.control._get_schedule(
                self.serial_number, schedule_type, period
            )

        base_reg = config.base_register
        start_reg = base_reg + (period * 2)
        params = await self.read_parameters(start_reg, 2)
        try:
            start_val, end_val = params[f"reg_{start_reg}"], params[f"reg_{start_reg + 1}"]
        except KeyError as err:
            raise LuxpowerDeviceError(
                f"Schedule registers {start_reg}-{start_reg + 1} were missing "
                "from the transport response"
            ) from err
        sh, sm = unpack_time(start_val)
        eh, em = unpack_time(end_val)
        return {"start_hour": sh, "start_minute": sm, "end_hour": eh, "end_minute": em}

    async def set_ac_charge_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set AC charge time period schedule.

        Args:
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await inverter.set_ac_charge_schedule(0, 23, 0, 7, 0)
            True
        """
        return await self._set_schedule(
            ScheduleType.AC_CHARGE, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_ac_charge_schedule(self, period: int) -> dict[str, int]:
        """Read AC charge time period schedule.

        Args:
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await inverter.get_ac_charge_schedule(0)
            >>> schedule
            {'start_hour': 23, 'start_minute': 0, 'end_hour': 7, 'end_minute': 0}
        """
        return await self._get_schedule(ScheduleType.AC_CHARGE, period)

    async def set_forced_charge_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set forced charge (PV charge priority) time period schedule.

        Args:
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await inverter.set_forced_charge_schedule(0, 8, 0, 16, 0)
            True
        """
        return await self._set_schedule(
            ScheduleType.FORCED_CHARGE, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_forced_charge_schedule(self, period: int) -> dict[str, int]:
        """Read forced charge (PV charge priority) time period schedule.

        Args:
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await inverter.get_forced_charge_schedule(0)
            >>> schedule
            {'start_hour': 8, 'start_minute': 0, 'end_hour': 16, 'end_minute': 0}
        """
        return await self._get_schedule(ScheduleType.FORCED_CHARGE, period)

    async def set_forced_discharge_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set forced discharge time period schedule.

        Args:
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await inverter.set_forced_discharge_schedule(0, 16, 0, 21, 0)
            True
        """
        return await self._set_schedule(
            ScheduleType.FORCED_DISCHARGE, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_forced_discharge_schedule(self, period: int) -> dict[str, int]:
        """Read forced discharge time period schedule.

        Args:
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await inverter.get_forced_discharge_schedule(0)
            >>> schedule
            {'start_hour': 16, 'start_minute': 0, 'end_hour': 21, 'end_minute': 0}
        """
        return await self._get_schedule(ScheduleType.FORCED_DISCHARGE, period)

    async def set_ac_first_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set AC first time period schedule (off-grid/SNA working mode).

        Registers 152-157 (packed hour|minute per register), verified by the
        live SNA12K-US register probe (docs/inverters/SNA12KUS_52XXXXXX68.json).

        Args:
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range

        Example:
            >>> await inverter.set_ac_first_schedule(0, 8, 0, 16, 0)
            True
        """
        return await self._set_schedule(
            ScheduleType.AC_FIRST, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_ac_first_schedule(self, period: int) -> dict[str, int]:
        """Read AC first time period schedule (off-grid/SNA working mode).

        Args:
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is not 0, 1, or 2

        Example:
            >>> schedule = await inverter.get_ac_first_schedule(0)
            >>> schedule
            {'start_hour': 8, 'start_minute': 0, 'end_hour': 16, 'end_minute': 0}
        """
        return await self._get_schedule(ScheduleType.AC_FIRST, period)

    async def set_gen_charge_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set Generator charge time period schedule (regs 256-259, 2 windows).

        Args:
            period: Time period index (0 or 1)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        return await self._set_schedule(
            ScheduleType.GEN_CHARGE, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_gen_charge_schedule(self, period: int) -> dict[str, int]:
        """Read Generator charge time period schedule (regs 256-259, 2 windows).

        Args:
            period: Time period index (0 or 1)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range
        """
        return await self._get_schedule(ScheduleType.GEN_CHARGE, period)

    async def set_off_grid_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set Off-Grid time period schedule (regs 269-274, 3 windows).

        Args:
            period: Time period index (0, 1, or 2)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        return await self._set_schedule(
            ScheduleType.OFF_GRID, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_off_grid_schedule(self, period: int) -> dict[str, int]:
        """Read Off-Grid time period schedule (regs 269-274, 3 windows).

        Args:
            period: Time period index (0, 1, or 2)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range
        """
        return await self._get_schedule(ScheduleType.OFF_GRID, period)

    async def set_peak_shaving_schedule(
        self,
        period: int,
        start_hour: int,
        start_minute: int,
        end_hour: int,
        end_minute: int,
    ) -> bool:
        """Set Peak Shaving time period schedule (regs 209-212, 2 windows).

        Args:
            period: Time period index (0 or 1)
            start_hour: Schedule start hour (0-23)
            start_minute: Schedule start minute (0-59)
            end_hour: Schedule end hour (0-23)
            end_minute: Schedule end minute (0-59)

        Returns:
            True if successful

        Raises:
            ValueError: If period, hour, or minute is out of range
        """
        return await self._set_schedule(
            ScheduleType.PEAK_SHAVING, period, start_hour, start_minute, end_hour, end_minute
        )

    async def get_peak_shaving_schedule(self, period: int) -> dict[str, int]:
        """Read Peak Shaving time period schedule (regs 209-212, 2 windows).

        Args:
            period: Time period index (0 or 1)

        Returns:
            Dictionary with start_hour, start_minute, end_hour, end_minute

        Raises:
            ValueError: If period is out of range
        """
        return await self._get_schedule(ScheduleType.PEAK_SHAVING, period)

    async def get_ac_charge_type(self) -> int:
        """Get AC charge type (what the charge schedule is based on).

        Returns:
            0 = Time, 1 = SOC/Volt, 2 = Time + SOC/Volt

        Example:
            >>> charge_type = await inverter.get_ac_charge_type()
            >>> charge_type  # 0 = Time, 1 = SOC/Volt, 2 = Time+SOC/Volt
            0
        """
        from pylxpweb.constants import (
            AC_CHARGE_TYPE_MASK,
            AC_CHARGE_TYPE_SHIFT,
            HOLD_AC_CHARGE_TYPE_REGISTER,
        )

        if self._transport is not None:
            raw = await self._read_modbus_register(HOLD_AC_CHARGE_TYPE_REGISTER)
            return (raw & AC_CHARGE_TYPE_MASK) >> AC_CHARGE_TYPE_SHIFT
        # Reg 120 is a bitfield; the cloud exposes the type as the named
        # BIT_AC_CHARGE_TYPE multi-value bit param, not a raw ``reg_120`` value.
        client = self._require_client(HOLD_AC_CHARGE_TYPE_REGISTER, "read")
        return await client.api.control.get_ac_charge_type(self.serial_number)

    async def set_ac_charge_type(self, charge_type: int) -> bool:
        """Set AC charge type (what the charge schedule is based on).

        Args:
            charge_type: 0 = Time, 1 = SOC/Volt, 2 = Time + SOC/Volt

        Returns:
            True if successful; in cloud mode, False if the API rejected the write

        Raises:
            ValueError: If charge_type is not 0, 1, or 2
            LuxpowerDeviceError: In transport mode, if a Modbus write fails
                (consistent with the other register-bit control operations).

        Example:
            >>> await inverter.set_ac_charge_type(0)  # Time-based
            True
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_TYPE_REGISTER

        if charge_type not in (0, 1, 2):
            raise ValueError(f"charge_type must be 0, 1, or 2, got {charge_type}")

        if self._transport is not None:
            # Named path: write_named_parameters performs the H120
            # read-modify-write while holding the transport operation lock,
            # so a concurrent sibling-field write (e.g.
            # BIT_GENERATOR_CHARGE_TYPE) cannot land between this method's
            # read and write and be silently reverted. A device-level
            # read + raw write here would reintroduce exactly that race.
            result = await self._transport.write_named_parameters(
                {"BIT_AC_CHARGE_TYPE": charge_type}
            )
            if not result:
                raise LuxpowerDeviceError(
                    f"Register {HOLD_AC_CHARGE_TYPE_REGISTER} write requires "
                    "a successful Modbus write"
                )
        else:
            # Reg 120 is a bitfield (the raw cloud write is rejected); set the
            # named BIT_AC_CHARGE_TYPE multi-value bit param server-side, which
            # preserves the other bits without a cross-HTTP read-modify-write.
            client = self._require_client(HOLD_AC_CHARGE_TYPE_REGISTER, "write")
            response = await client.api.control.set_ac_charge_type(self.serial_number, charge_type)
            result = bool(response.success)

        if result:
            self._invalidate_parameters_cache()

        return result

    # ============================================================================
    # AC Charge SOC/Voltage Threshold Operations
    # ============================================================================
    # These thresholds control when AC charging starts/stops based on battery
    # SOC or voltage. Used when charge type is SOC/Volt or Time+SOC/Volt.
    # Registers 158-161, verified via Modbus probe 2026-02-13.

    async def get_ac_charge_soc_limits(self) -> dict[str, int | None]:
        """Get AC charge start/stop SOC thresholds.

        These control when AC charging starts and stops based on battery SOC.
        Active when charge type is SOC/Volt or Time+SOC/Volt.

        Returns:
            Dictionary with:
            - start_soc: Battery SOC (%) to start AC charging (0-90)
            - end_soc: Battery SOC (%) to stop AC charging (0-101; 101 = never
              stop): register 161 on off-grid models, 67 on all others

            A value that was not in the answer is None. Before
            :meth:`detect_features`, each call also reads the type code
            (register 19), and end_soc is None if the answer lacks it.

        Example:
            >>> limits = await inverter.get_ac_charge_soc_limits()
            >>> limits
            {'start_soc': 20, 'end_soc': 100}
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_START_SOC

        start = self._settings_from(
            await self.read_parameters(HOLD_AC_CHARGE_START_SOC, 1), (HOLD_AC_CHARGE_START_SOC,)
        )

        stop_register = await self._ac_charge_stop_register()
        end = None
        if stop_register is not None:
            end_params = await self.read_parameters(stop_register, 1)
            end = self._settings_from(end_params, (stop_register,))[stop_register]

        return {
            "start_soc": _whole(start[HOLD_AC_CHARGE_START_SOC]),
            "end_soc": _whole(end),
        }

    async def set_ac_charge_soc_limits(self, start_soc: int, end_soc: int) -> bool:
        """Set AC charge start/stop SOC thresholds.

        The stop limit goes to register 67 on every model. The 12000XP and 6000XP
        stop at register 161 instead, so there it has no effect, and
        :meth:`get_ac_charge_soc_limits` doesn't return it (#474).

        Args:
            start_soc: Battery SOC (%) to start AC charging (0-90)
            end_soc: Battery SOC (%) to stop AC charging (0-101), reg 67.
                101 = never stop AC charging (used for cell balancing).

        Returns:
            True if successful

        Raises:
            ValueError: If SOC values are out of range

        Example:
            >>> await inverter.set_ac_charge_soc_limits(start_soc=20, end_soc=100)
            True
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_SOC_LIMIT, HOLD_AC_CHARGE_START_SOC

        if not 0 <= start_soc <= 90:
            raise ValueError(f"start_soc must be 0-90, got {start_soc}")
        if not 0 <= end_soc <= 101:
            raise ValueError(f"end_soc must be 0-101, got {end_soc}")

        return await self.write_parameters(
            {HOLD_AC_CHARGE_START_SOC: start_soc, HOLD_AC_CHARGE_SOC_LIMIT: end_soc}
        )

    async def get_ac_charge_voltage_limits(self) -> dict[str, float | None]:
        """Get AC charge start/stop voltage thresholds.

        These control when AC charging starts and stops based on battery voltage.
        Active when charge type is SOC/Volt or Time+SOC/Volt.

        Returns:
            Dictionary with:
            - start_voltage: Battery voltage (V) to start AC charging
            - end_voltage: Battery voltage (V) to stop AC charging

            A value that was not in the answer is None. Tenths of a volt are
            kept.

        Example:
            >>> limits = await inverter.get_ac_charge_voltage_limits()
            >>> limits
            {'start_voltage': 40.0, 'end_voltage': 58.0}
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_END_VOLTAGE, HOLD_AC_CHARGE_START_VOLTAGE

        values = self._settings_from(
            await self.read_parameters(HOLD_AC_CHARGE_START_VOLTAGE, 2),
            (HOLD_AC_CHARGE_START_VOLTAGE, HOLD_AC_CHARGE_END_VOLTAGE),
        )
        return {
            "start_voltage": values[HOLD_AC_CHARGE_START_VOLTAGE],
            "end_voltage": values[HOLD_AC_CHARGE_END_VOLTAGE],
        }

    async def set_ac_charge_voltage_limits(self, start_voltage: int, end_voltage: int) -> bool:
        """Set AC charge start/stop voltage thresholds.

        Only whole volt values are accepted (inverter rejects fractional volts).

        Args:
            start_voltage: Battery voltage (V) to start AC charging (39-52)
            end_voltage: Battery voltage (V) to stop AC charging (48-59)

        Returns:
            True if successful

        Raises:
            ValueError: If voltage values are out of range

        Example:
            >>> await inverter.set_ac_charge_voltage_limits(
            ...     start_voltage=40, end_voltage=58
            ... )
            True
        """
        from pylxpweb.constants import HOLD_AC_CHARGE_END_VOLTAGE, HOLD_AC_CHARGE_START_VOLTAGE

        if not isinstance(start_voltage, int):
            raise ValueError(f"start_voltage must be a whole number, got {start_voltage}")
        if not isinstance(end_voltage, int):
            raise ValueError(f"end_voltage must be a whole number, got {end_voltage}")
        if not 39 <= start_voltage <= 52:
            raise ValueError(f"start_voltage must be 39-52V, got {start_voltage}")
        if not 48 <= end_voltage <= 59:
            raise ValueError(f"end_voltage must be 48-59V, got {end_voltage}")

        return await self.write_parameters(
            {
                HOLD_AC_CHARGE_START_VOLTAGE: start_voltage * 10,
                HOLD_AC_CHARGE_END_VOLTAGE: end_voltage * 10,
            }
        )

    # ============================================================================
    # Sporadic Charge Operations
    # ============================================================================
    # Sporadic charge is controlled via register 233, bit 12.
    # Confirmed via web UI toggle + Modbus read on FlexBOSS21 (FAAB-2525).

    async def get_sporadic_charge(self) -> bool:
        """Get sporadic charge enabled state.

        Returns:
            True if sporadic charge is enabled, False otherwise

        Raises:
            LuxpowerDeviceError: If the answer lacks the setting, as on
                firmware without it

        Example:
            >>> enabled = await inverter.get_sporadic_charge()
            >>> enabled
            True
        """
        from pylxpweb.constants import FUNC_EN_2_BIT_SPORADIC_CHARGE, FUNC_EN_2_REGISTER

        return await self._get_register_bit(FUNC_EN_2_REGISTER, FUNC_EN_2_BIT_SPORADIC_CHARGE)

    async def set_sporadic_charge(self, enabled: bool) -> bool:
        """Enable or disable sporadic charge.

        Uses read-modify-write to preserve other bits in register 233.

        Args:
            enabled: True to enable sporadic charge, False to disable

        Returns:
            True if successful

        Example:
            >>> await inverter.set_sporadic_charge(True)
            True
        """
        from pylxpweb.constants import FUNC_EN_2_BIT_SPORADIC_CHARGE, FUNC_EN_2_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_EN_2_REGISTER, FUNC_EN_2_BIT_SPORADIC_CHARGE, enabled
        )

    # ============================================================================
    # Charge Last Mode Operations
    # ============================================================================
    # Register 110 bit 4: charge battery only after loads are satisfied.
    # Mapped in inverter_holding.py as "charge_last" (FUNC_CHARGE_LAST).

    async def get_charge_last(self) -> bool:
        """Get charge last mode.

        When enabled, the inverter charges the battery only after house
        loads are satisfied (PV surplus goes to battery).

        Returns:
            True if charge last is enabled

        Example:
            >>> await inverter.get_charge_last()
            False
        """
        from pylxpweb.constants import FUNC_SYS_BIT_CHARGE_LAST, FUNC_SYS_REGISTER

        return await self._get_register_bit(FUNC_SYS_REGISTER, FUNC_SYS_BIT_CHARGE_LAST)

    async def set_charge_last(self, enabled: bool) -> bool:
        """Enable or disable charge last mode.

        Args:
            enabled: True to charge battery only after loads are satisfied

        Returns:
            True if successful

        Example:
            >>> await inverter.set_charge_last(True)
            True
        """
        from pylxpweb.constants import FUNC_SYS_BIT_CHARGE_LAST, FUNC_SYS_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_SYS_REGISTER, FUNC_SYS_BIT_CHARGE_LAST, enabled
        )

    # ============================================================================
    # Battery Charge/Discharge Control Mode Operations
    # ============================================================================
    # Controls whether battery charge/discharge limits are based on SOC or Voltage.
    # Register 179 bits 9 and 10, confirmed via live toggle 2026-02-18.

    async def get_battery_charge_control(self) -> bool:
        """Get battery charge control mode.

        Returns:
            False = SOC mode, True = Voltage mode

        Example:
            >>> is_voltage = await inverter.get_battery_charge_control()
            >>> is_voltage
            False  # SOC mode
        """
        from pylxpweb.constants import FUNC_EXT_BIT_BAT_CHARGE_CONTROL, FUNC_EXT_REGISTER

        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_BAT_CHARGE_CONTROL)

    async def set_battery_charge_control(self, voltage_mode: bool) -> bool:
        """Set battery charge control mode.

        Args:
            voltage_mode: True for Voltage mode, False for SOC mode

        Returns:
            True if successful

        Example:
            >>> await inverter.set_battery_charge_control(voltage_mode=True)
            True
        """
        from pylxpweb.constants import FUNC_EXT_BIT_BAT_CHARGE_CONTROL, FUNC_EXT_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_EXT_REGISTER, FUNC_EXT_BIT_BAT_CHARGE_CONTROL, voltage_mode
        )

    async def get_battery_discharge_control(self) -> bool:
        """Get battery discharge control mode.

        Returns:
            False = SOC mode, True = Voltage mode

        Example:
            >>> is_voltage = await inverter.get_battery_discharge_control()
            >>> is_voltage
            False  # SOC mode
        """
        from pylxpweb.constants import FUNC_EXT_BIT_BAT_DISCHARGE_CONTROL, FUNC_EXT_REGISTER

        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_BAT_DISCHARGE_CONTROL)

    async def set_battery_discharge_control(self, voltage_mode: bool) -> bool:
        """Set battery discharge control mode.

        Args:
            voltage_mode: True for Voltage mode, False for SOC mode

        Returns:
            True if successful

        Example:
            >>> await inverter.set_battery_discharge_control(voltage_mode=True)
            True
        """
        from pylxpweb.constants import FUNC_EXT_BIT_BAT_DISCHARGE_CONTROL, FUNC_EXT_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_EXT_REGISTER, FUNC_EXT_BIT_BAT_DISCHARGE_CONTROL, voltage_mode
        )

    # -- Friendly mode-aware helpers ------------------------------------------
    # These wrap the raw bool primitives above with the BatteryControlMode enum
    # and derive the currently-active limit from the live regime, so callers do
    # not re-implement the "which register is active" logic.

    async def get_battery_charge_control_mode(self) -> BatteryControlMode:
        """Get the battery charge control regime as a :class:`BatteryControlMode`.

        Friendly wrapper over :meth:`get_battery_charge_control` (which returns a
        raw bool). Works in cloud, hybrid and local modes.
        """
        return BatteryControlMode.from_voltage_flag(await self.get_battery_charge_control())

    async def set_battery_charge_control_mode(self, mode: BatteryControlMode) -> bool:
        """Set the battery charge control regime (SOC or Voltage)."""
        return await self.set_battery_charge_control(mode.is_voltage)

    async def get_battery_discharge_control_mode(self) -> BatteryControlMode:
        """Get the battery discharge control regime as a :class:`BatteryControlMode`."""
        return BatteryControlMode.from_voltage_flag(await self.get_battery_discharge_control())

    async def set_battery_discharge_control_mode(self, mode: BatteryControlMode) -> bool:
        """Set the battery discharge control regime (SOC or Voltage)."""
        return await self.set_battery_discharge_control(mode.is_voltage)

    async def get_active_charge_limit(self) -> dict[str, Any]:
        """Return the charge ceiling the inverter is currently honoring.

        Derives from the live charge regime (reg 179 bit 9): SOC mode → system
        charge SOC limit (%, reg 227); Voltage mode → system charge voltage
        limit (V, reg 228). The other register is ignored by firmware until the
        regime is switched.

        Returns ``{"mode": BatteryControlMode, "value": <number>, "unit": "%"|"V"}``.
        """
        mode = await self.get_battery_charge_control_mode()
        if mode.is_voltage:
            return {
                "mode": mode,
                "value": await self.get_system_charge_volt_limit(),
                "unit": "V",
            }
        return {
            "mode": mode,
            "value": await self.get_system_charge_soc_limit(),
            "unit": "%",
        }

    async def get_active_discharge_cutoff(self, *, off_grid: bool = False) -> dict[str, Any]:
        """Return the discharge cutoff the inverter is currently honoring.

        Derives from the live discharge regime (reg 179 bit 10): SOC mode →
        discharge cutoff SOC (%); Voltage mode → end-of-discharge voltage (V).
        Pass ``off_grid=True`` for the EPS/off-grid cutoff (regs 125 / 100),
        otherwise the on-grid cutoff (regs 105 / 169) is returned.

        Returns ``{"mode": BatteryControlMode, "value": <number>, "unit": "%"|"V"}``.
        """
        mode = await self.get_battery_discharge_control_mode()
        if mode.is_voltage:
            value: float = (
                await self.get_off_grid_cutoff_voltage()
                if off_grid
                else await self.get_on_grid_cutoff_voltage()
            )
            return {"mode": mode, "value": value, "unit": "V"}
        soc_value: int = (
            await self.get_off_grid_cutoff_soc()
            if off_grid
            else await self.get_on_grid_cutoff_soc()
        )
        return {"mode": mode, "value": soc_value, "unit": "%"}

    # ============================================================================
    # AC Couple Operations (GH eg4_web_monitor#472)
    # ============================================================================
    # Register 179 bit 11 (FUNC_AC_COUPLING_FUNCTION). This local path ships
    # on the lineage evidence recorded in constants/registers.py; the strict
    # raw↔named lockstep toggle remains an outstanding #472 capture. These
    # overrides give the cloud-only BaseInverter methods the same dual-path
    # dispatch used by the other register-179 function controls.

    async def get_ac_couple_status(self) -> bool:
        """Get the inverter-level AC couple function status.

        Reads register 179 bit 11 via the transport when one is attached,
        otherwise via the cloud named-parameter read.

        Returns:
            True if AC coupling is enabled, False otherwise
        """
        from pylxpweb.constants import FUNC_EXT_BIT_AC_COUPLING, FUNC_EXT_REGISTER

        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_AC_COUPLING)

    async def set_ac_couple(self, enabled: bool) -> bool:
        """Enable or disable the inverter-level AC couple function.

        Transport-FIRST, unlike the client-first base: an attached transport
        writes the named bit through the transport's lock-held
        read-modify-write, and only a transport-less instance falls back to
        the cloud endpoint.

        The lock matters here specifically. Register 179 already carried one
        local writer (Grid Peak Shaving, bit 7); bit 11 makes two, and a raw
        read-modify-write drops whichever bit lands between the two writers'
        read and write — reproduced as a lost bit 7 (pylxpweb#254, which put
        the whole library on the lock-held named write). Passing
        ``cloud_write=None`` selects that route here.

        Args:
            enabled: True to enable AC coupling, False to disable it

        Returns:
            True if successful

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.
        """
        from functools import partial

        from pylxpweb.constants import FUNC_EXT_BIT_AC_COUPLING, FUNC_EXT_REGISTER

        client = self._client
        cloud_write: Callable[[str], Awaitable[SuccessResponse]] | None = None
        if self._transport is None and client is not None:
            cloud_write = partial(
                client.api.control.set_inverter_ac_couple_enabled, enabled=enabled
            )
        return await self._set_client_first_function_bit(
            FUNC_EXT_REGISTER,
            FUNC_EXT_BIT_AC_COUPLING,
            enabled,
            cloud_write,
        )

    # ============================================================================
    # PV Sell to Grid / Export PV Only Operations (GH eg4_web_monitor#135)
    # ============================================================================
    # Register 179 bit 3 (FUNC_PV_SELL_TO_GRID_EN, "Export PV Only" in the EG4
    # web UI).  Bit pinned 2026-06-12 ~16:05-16:07 PT via authorized live
    # cloud toggles with raw verification (remoteRead (179,1) valueFrame,
    # base64 LE uint16) on BOTH 12K-hybrid models: FlexBOSS21 52842P0581 and
    # 18kPV 4512670118 each toggled raw 0x104c <-> 0x1044 (XOR 0x0008 =
    # single bit 3) in lockstep with the named param, restores verified by
    # re-read.  These overrides replace the cloud-only BaseInverter
    # implementations with the same dual-path dispatch the battery
    # charge/discharge control bits (9/10) use.

    async def get_pv_sell_to_grid_status(self) -> bool:
        """Get current PV sell to grid (Export PV Only) status.

        Reads register 179 bit 3 via the transport when one is attached,
        otherwise via the cloud named-parameter read.

        Returns:
            True if Export PV Only is enabled, False otherwise

        Example:
            >>> is_enabled = await inverter.get_pv_sell_to_grid_status()
            >>> is_enabled
            True
        """
        from pylxpweb.constants import FUNC_EXT_BIT_PV_SELL_TO_GRID, FUNC_EXT_REGISTER

        return await self._get_register_bit(FUNC_EXT_REGISTER, FUNC_EXT_BIT_PV_SELL_TO_GRID)

    async def set_pv_sell_to_grid(self, enabled: bool) -> bool:
        """Enable or disable PV sell to grid ("Export PV Only").

        Routing is transport-first: when a transport is attached, its
        lock-held named-parameter RMW updates register 179 bit 3 atomically
        relative to other transport operations. Without a transport, the
        cloud function-control API applies the named bit server-side.

        Args:
            enabled: True to only export PV surplus (never battery)

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write.

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.set_pv_sell_to_grid(True)
            True
        """
        from pylxpweb.constants import FUNC_EXT_BIT_PV_SELL_TO_GRID, FUNC_EXT_REGISTER

        return await self._set_modbus_register_bit(
            FUNC_EXT_REGISTER, FUNC_EXT_BIT_PV_SELL_TO_GRID, enabled
        )

    async def enable_pv_sell_to_grid(self) -> bool:
        """Enable PV sell to grid ("Export PV Only" in the EG4 web UI).

        This override deliberately remains transport-first. An attached
        transport uses its lock-held named RMW for register 179 bit 3;
        without one, the cloud applies the named bit server-side.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write.

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.enable_pv_sell_to_grid()
            True
        """
        return await self.set_pv_sell_to_grid(True)

    async def disable_pv_sell_to_grid(self) -> bool:
        """Disable PV sell to grid ("Export PV Only" in the EG4 web UI).

        This override deliberately remains transport-first. An attached
        transport uses its lock-held named RMW for register 179 bit 3;
        without one, the cloud applies the named bit server-side.

        Returns:
            True if successful; in cloud mode, False if the API rejected the
            write.

        Raises:
            LuxpowerDeviceError: If the transport write fails, or if neither
                a transport nor a cloud client is attached.

        Example:
            >>> await inverter.disable_pv_sell_to_grid()
            True
        """
        return await self.set_pv_sell_to_grid(False)

    # ============================================================================
    # Battery Charge/Discharge Current Limit Operations (Modbus)
    # ============================================================================
    # Register 101: charge current limit in amps (no scaling)
    # Register 102: discharge current limit in amps (no scaling)
    # Confirmed via live Modbus testing 2026-02-18 on FlexBOSS21.

    async def get_charge_current_limit(self) -> int:
        """Get battery charge current limit via Modbus.

        Returns:
            Charge current limit in amps

        Example:
            >>> amps = await inverter.get_charge_current_limit()
            >>> amps
            249
        """
        from pylxpweb.constants import HOLD_LEAD_ACID_CHARGE_RATE

        return await self._read_modbus_register(HOLD_LEAD_ACID_CHARGE_RATE)

    async def set_charge_current_limit(self, current_amps: int) -> bool:
        """Set battery charge current limit via Modbus.

        Args:
            current_amps: Charge current limit in amps (0-250 for FlexBOSS21)

        Returns:
            True if successful

        Example:
            >>> await inverter.set_charge_current_limit(140)
            True
        """
        from pylxpweb.constants import HOLD_LEAD_ACID_CHARGE_RATE

        if current_amps < 0:
            raise ValueError(f"current_amps must be non-negative, got {current_amps}")
        return await self._write_modbus_register(HOLD_LEAD_ACID_CHARGE_RATE, current_amps)

    async def get_discharge_current_limit(self) -> int:
        """Get battery discharge current limit via Modbus.

        Returns:
            Discharge current limit in amps

        Example:
            >>> amps = await inverter.get_discharge_current_limit()
            >>> amps
            249
        """
        from pylxpweb.constants import HOLD_LEAD_ACID_DISCHARGE_RATE

        return await self._read_modbus_register(HOLD_LEAD_ACID_DISCHARGE_RATE)

    async def set_discharge_current_limit(self, current_amps: int) -> bool:
        """Set battery discharge current limit via Modbus.

        Args:
            current_amps: Discharge current limit in amps (0-250 for FlexBOSS21)

        Returns:
            True if successful

        Example:
            >>> await inverter.set_discharge_current_limit(140)
            True
        """
        from pylxpweb.constants import HOLD_LEAD_ACID_DISCHARGE_RATE

        if current_amps < 0:
            raise ValueError(f"current_amps must be non-negative, got {current_amps}")
        return await self._write_modbus_register(HOLD_LEAD_ACID_DISCHARGE_RATE, current_amps)

    # ============================================================================
    # System Charge SOC Limit Operations (Modbus)
    # ============================================================================
    # Register 227: system charge SOC limit (0-100%, or 101 for top balancing)
    # Verified via live testing 2026-01-27 on FlexBOSS21.
    # Active when battery charge control is in SOC mode (reg 179 bit 9 = 0).

    async def get_system_charge_soc_limit(self) -> int:
        """Get system charge SOC limit via Modbus.

        Returns:
            SOC limit percentage (0-100, or 101 for top balancing)

        Example:
            >>> soc = await inverter.get_system_charge_soc_limit()
            >>> soc
            98
        """
        from pylxpweb.constants import HOLD_SYSTEM_CHARGE_SOC_LIMIT

        return await self._read_modbus_register(HOLD_SYSTEM_CHARGE_SOC_LIMIT)

    async def set_system_charge_soc_limit(self, soc_percent: int) -> bool:
        """Set system charge SOC limit via Modbus.

        Args:
            soc_percent: SOC limit (0-100, or 101 for top balancing)

        Returns:
            True if successful

        Raises:
            ValueError: If soc_percent is out of range

        Example:
            >>> await inverter.set_system_charge_soc_limit(98)
            True
        """
        from pylxpweb.constants import HOLD_SYSTEM_CHARGE_SOC_LIMIT

        if not 0 <= soc_percent <= 101:
            raise ValueError(f"soc_percent must be 0-101, got {soc_percent}")
        return await self._write_modbus_register(HOLD_SYSTEM_CHARGE_SOC_LIMIT, soc_percent)

    # ============================================================================
    # System Charge Voltage Limit Operations (Modbus)
    # ============================================================================
    # Register 228: system charge voltage limit in decivolts (×10)
    # Confirmed via live Modbus testing 2026-02-18 on FlexBOSS21.
    # Active when battery charge control is in Voltage mode (reg 179 bit 9).

    async def get_system_charge_volt_limit(self) -> float:
        """Get system charge voltage limit via Modbus.

        Returns:
            Voltage limit in volts (e.g. 58.0)

        Example:
            >>> volts = await inverter.get_system_charge_volt_limit()
            >>> volts
            58.0
        """
        from pylxpweb.constants import HOLD_SYSTEM_CHARGE_VOLT_LIMIT

        raw = await self._read_modbus_register(HOLD_SYSTEM_CHARGE_VOLT_LIMIT)
        return raw / 10.0

    async def set_system_charge_volt_limit(self, voltage: float) -> bool:
        """Set system charge voltage limit via Modbus.

        Args:
            voltage: Voltage limit in volts (e.g. 58.0). Stored as ×10
                     integer (580). Only whole and half-volt values
                     are representable.

        Returns:
            True if successful

        Example:
            >>> await inverter.set_system_charge_volt_limit(58.0)
            True
        """
        from pylxpweb.constants import HOLD_SYSTEM_CHARGE_VOLT_LIMIT

        raw = int(round(voltage * 10))
        if raw <= 0:
            raise ValueError(f"voltage must be positive, got {voltage}")
        return await self._write_modbus_register(HOLD_SYSTEM_CHARGE_VOLT_LIMIT, raw)

    # ============================================================================
    # Discharge Cutoff SOC Operations (Modbus)
    # ============================================================================
    # Register 105: on-grid discharge cutoff SOC (verified)
    # Register 125: off-grid (EPS) discharge cutoff SOC (verified 2026-01-27)

    async def get_on_grid_cutoff_soc(self) -> int:
        """Get on-grid discharge cutoff SOC via Modbus.

        The inverter stops discharging the battery when SOC drops to
        this level while grid-connected.

        Returns:
            Cutoff SOC percentage (0-100)

        Example:
            >>> soc = await inverter.get_on_grid_cutoff_soc()
            >>> soc
            20
        """
        from pylxpweb.constants import HOLD_DISCHG_CUT_OFF_SOC_EOD

        return await self._read_modbus_register(HOLD_DISCHG_CUT_OFF_SOC_EOD)

    async def set_on_grid_cutoff_soc(self, soc_percent: int) -> bool:
        """Set on-grid discharge cutoff SOC via Modbus.

        Args:
            soc_percent: Cutoff SOC percentage (0-100)

        Returns:
            True if successful

        Raises:
            ValueError: If soc_percent is out of range

        Example:
            >>> await inverter.set_on_grid_cutoff_soc(20)
            True
        """
        from pylxpweb.constants import (
            HOLD_DISCHG_CUT_OFF_SOC_EOD,
            ONGRID_DISCHARGE_CUTOFF_SOC_MAX,
            ONGRID_DISCHARGE_CUTOFF_SOC_MIN,
        )

        if not ONGRID_DISCHARGE_CUTOFF_SOC_MIN <= soc_percent <= ONGRID_DISCHARGE_CUTOFF_SOC_MAX:
            raise ValueError(
                "soc_percent must be "
                f"{ONGRID_DISCHARGE_CUTOFF_SOC_MIN}-{ONGRID_DISCHARGE_CUTOFF_SOC_MAX}, "
                f"got {soc_percent}"
            )
        return await self._write_modbus_register(HOLD_DISCHG_CUT_OFF_SOC_EOD, soc_percent)

    async def get_off_grid_cutoff_soc(self) -> int:
        """Get off-grid (EPS) discharge cutoff SOC via Modbus.

        The inverter stops discharging the battery when SOC drops to
        this level while in off-grid/EPS mode.

        Returns:
            Cutoff SOC percentage (0-100)

        Example:
            >>> soc = await inverter.get_off_grid_cutoff_soc()
            >>> soc
            20
        """
        from pylxpweb.constants import HOLD_SOC_LOW_LIMIT_EPS_DISCHG

        return await self._read_modbus_register(HOLD_SOC_LOW_LIMIT_EPS_DISCHG)

    async def set_off_grid_cutoff_soc(self, soc_percent: int) -> bool:
        """Set off-grid (EPS) discharge cutoff SOC via Modbus.

        Args:
            soc_percent: Cutoff SOC percentage (0-100)

        Returns:
            True if successful

        Raises:
            ValueError: If soc_percent is out of range

        Example:
            >>> await inverter.set_off_grid_cutoff_soc(20)
            True
        """
        from pylxpweb.constants import HOLD_SOC_LOW_LIMIT_EPS_DISCHG

        if not 0 <= soc_percent <= 100:
            raise ValueError(f"soc_percent must be 0-100, got {soc_percent}")
        return await self._write_modbus_register(HOLD_SOC_LOW_LIMIT_EPS_DISCHG, soc_percent)

    # ============================================================================
    # On-Grid Discharge Cutoff Voltage Operations (Modbus)
    # ============================================================================
    # Register 169: on-grid discharge cutoff voltage in decivolts (×10)
    # Confirmed via live Modbus testing 2026-02-18 on FlexBOSS21.

    async def get_on_grid_cutoff_voltage(self) -> float:
        """Get on-grid discharge cutoff voltage via Modbus.

        The inverter stops discharging the battery when its voltage
        drops to this level while grid-connected.

        Returns:
            Cutoff voltage in volts (e.g. 40.0)

        Example:
            >>> volts = await inverter.get_on_grid_cutoff_voltage()
            >>> volts
            40.0
        """
        from pylxpweb.constants import HOLD_ON_GRID_EOD_VOLTAGE

        raw = await self._read_modbus_register(HOLD_ON_GRID_EOD_VOLTAGE)
        return raw / 10.0

    async def set_on_grid_cutoff_voltage(self, voltage: float) -> bool:
        """Set on-grid discharge cutoff voltage via Modbus.

        Args:
            voltage: Cutoff voltage in volts (e.g. 40.0). Stored as ×10.

        Returns:
            True if successful

        Example:
            >>> await inverter.set_on_grid_cutoff_voltage(40.0)
            True
        """
        from pylxpweb.constants import HOLD_ON_GRID_EOD_VOLTAGE

        raw = int(round(voltage * 10))
        if raw <= 0:
            raise ValueError(f"voltage must be positive, got {voltage}")
        return await self._write_modbus_register(HOLD_ON_GRID_EOD_VOLTAGE, raw)

    # ============================================================================
    # Off-Grid Discharge Cutoff Voltage Operations (Modbus)
    # ============================================================================
    # Register 100: off-grid discharge cutoff voltage in decivolts (×10)
    # API name: HOLD_LEAD_ACID_DISCHARGE_CUT_OFF_VOLT
    # Previously mislabeled as HOLD_BAT_VOLT_MIN_CHG ("battery min charge voltage").
    # Confirmed via live Modbus testing 2026-02-18 on FlexBOSS21.

    async def get_off_grid_cutoff_voltage(self) -> float:
        """Get off-grid (EPS) discharge cutoff voltage via Modbus.

        The inverter stops discharging the battery when its voltage
        drops to this level while in off-grid/EPS mode.

        Returns:
            Cutoff voltage in volts (e.g. 40.0)

        Example:
            >>> volts = await inverter.get_off_grid_cutoff_voltage()
            >>> volts
            40.0
        """
        from pylxpweb.constants import HOLD_OFF_GRID_EOD_VOLTAGE

        raw = await self._read_modbus_register(HOLD_OFF_GRID_EOD_VOLTAGE)
        return raw / 10.0

    async def set_off_grid_cutoff_voltage(self, voltage: float) -> bool:
        """Set off-grid (EPS) discharge cutoff voltage via Modbus.

        Args:
            voltage: Cutoff voltage in volts (e.g. 40.0). Stored as ×10.

        Returns:
            True if successful

        Example:
            >>> await inverter.set_off_grid_cutoff_voltage(40.0)
            True
        """
        from pylxpweb.constants import HOLD_OFF_GRID_EOD_VOLTAGE

        raw = int(round(voltage * 10))
        if raw <= 0:
            raise ValueError(f"voltage must be positive, got {voltage}")
        return await self._write_modbus_register(HOLD_OFF_GRID_EOD_VOLTAGE, raw)

    # ============================================================================
    # Discharge Start Threshold Operations (Modbus)
    # ============================================================================
    # Register 116: start battery discharge when grid import exceeds this wattage.
    # Confirmed via live Modbus testing 2026-02-18 on FlexBOSS21.

    async def get_start_discharge_power(self) -> int:
        """Get discharge start threshold (P_import) via Modbus.

        The inverter starts discharging the battery when grid import
        power exceeds this threshold.

        Returns:
            Threshold in watts

        Example:
            >>> watts = await inverter.get_start_discharge_power()
            >>> watts
            100
        """
        from pylxpweb.constants import HOLD_P_TO_USER_START_DISCHG

        return await self._read_modbus_register(HOLD_P_TO_USER_START_DISCHG)

    async def set_start_discharge_power(self, watts: int) -> bool:
        """Set discharge start threshold (P_import) via Modbus.

        Args:
            watts: Start discharging when grid import exceeds this (W)

        Returns:
            True if successful

        Example:
            >>> await inverter.set_start_discharge_power(100)
            True
        """
        from pylxpweb.constants import HOLD_P_TO_USER_START_DISCHG

        if watts < 0:
            raise ValueError(f"watts must be non-negative, got {watts}")
        return await self._write_modbus_register(HOLD_P_TO_USER_START_DISCHG, watts)

    # TODO: Charge priority schedule (regs 76-81) and forced discharge schedule
    # (regs 82-89) are not yet implemented. The existing HOLD_DISCHG_* constants
    # (regs 74-79) are named as "Discharge" but per the EG4-18KPV-12LV Modbus
    # Protocol PDF, these are actually "Charging Priority" (ChgFirst*) registers.
    # The real forced discharge registers start at 82. Additionally, there may be
    # variation in register mappings between Luxpower-branded and EG4-branded
    # inverters — the EG4 PDF is the only verified source, and further investigation
    # is needed across different brands/models. Once the mismapping is investigated
    # and resolved, they can follow the same pattern as set_ac_charge_schedule().
