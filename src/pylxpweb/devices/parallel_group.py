"""ParallelGroup class for inverters in parallel operation.

This module provides the ParallelGroup class that represents a group of
inverters operating in parallel, optionally with a MID (GridBOSS) device.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pylxpweb.provenance import EnergyProvenance, derived_provenance, unknown_provenance

if TYPE_CHECKING:
    from pylxpweb import LuxpowerClient
    from pylxpweb.models import EnergyInfo

    from .inverters.base import BaseInverter
    from .mid_device import MIDDevice
    from .station import Station


class ParallelGroup:
    """Represents a group of inverters operating in parallel.

    In the Luxpower/EG4 system, multiple inverters can operate in parallel
    to increase total power capacity. The parallel group may include:
    - Multiple inverters (2 or more)
    - Optional MID device (GridBOSS) for grid management

    Example:
        ```python
        # Access parallel groups from station
        station = await client.get_station(plant_id)

        for group in station.parallel_groups:
            print(f"Group {group.name}: {len(group.inverters)} inverters")

            if group.mid_device:
                print(f"  GridBOSS: {group.mid_device.serial_number}")

            for inverter in group.inverters:
                await inverter.refresh()
                print(f"  Inverter {inverter.serial_number}: {inverter.ac_output_power}W")
        ```
    """

    def __init__(
        self,
        client: LuxpowerClient,
        station: Station,
        name: str,
        first_device_serial: str,
    ) -> None:
        """Initialize parallel group.

        Args:
            client: LuxpowerClient instance for API access
            station: Parent station object
            name: Group identifier (typically "A", "B", etc.)
            first_device_serial: Serial number of first device in group
        """
        self._client = client
        self.station = station
        self.name = name
        self.first_device_serial = first_device_serial

        # Device collections (loaded by factory methods)
        self.inverters: list[BaseInverter] = []
        self.mid_device: MIDDevice | None = None

        # Energy data (private - use properties for access)
        self._energy: EnergyInfo | None = None

    async def refresh(self) -> None:
        """Refresh runtime data for all devices in group.

        This refreshes:
        - All inverters in the group
        - MID device if present
        - Parallel group energy data
        """
        import asyncio

        tasks = []

        # Refresh all inverters (all inverters have refresh method)
        for inverter in self.inverters:
            tasks.append(inverter.refresh())

        # Refresh MID device (check for None, mid_device always has refresh method)
        if self.mid_device:
            tasks.append(self.mid_device.refresh())

        # Fetch parallel group energy data if we have inverters
        if self.inverters:
            first_serial = self.inverters[0].serial_number
            tasks.append(self._fetch_energy_data(first_serial))

        # Execute concurrently
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _has_local_energy(self) -> bool:
        """Check if all inverters have local transport energy data.

        Returns:
            True if every inverter has transport energy data available.
        """
        if not self.inverters:
            return False
        return all(inv._transport_energy is not None for inv in self.inverters)

    def _compute_energy_from_inverters(self) -> EnergyInfo:
        """Compute parallel group energy by summing individual inverter energy.

        Sums energy properties from all inverters' local transport data.
        Returns an EnergyInfo in raw API format (0.1 kWh units) so existing
        properties that call scale_energy_value work unchanged.

        Returns:
            Synthetic EnergyInfo with summed values.
        """

        provenance: dict[str, EnergyProvenance] = {}
        source_id = f"parallel:{self.first_device_serial}:{self.name}"

        def _sum_field(attr: str, api_field: str) -> int:
            """Sum a transport energy field across inverters, converting kWh to 0.1 kWh."""
            total = 0.0
            components: list[EnergyProvenance] = []
            for inv in self.inverters:
                snapshot = inv._transport_energy
                val = getattr(snapshot, attr, None)
                if val is not None:
                    total += float(val)
                component = (
                    snapshot.provenance.get(attr)
                    if snapshot is not None and val is not None
                    else None
                )
                components.append(
                    component
                    or unknown_provenance(f"inverter:{inv.serial_number}", field_name=attr)
                )
            provenance[api_field] = derived_provenance(source_id, components, field_name=api_field)
            # Convert kWh back to raw API units (0.1 kWh)
            return int(round(total * 10))

        from pylxpweb.models import EnergyInfo as EnergyInfoModel

        today_yield = _sum_field("pv_energy_today", "todayYielding")
        today_charge = _sum_field("charge_energy_today", "todayCharging")
        today_discharge = _sum_field("discharge_energy_today", "todayDischarging")
        today_import = _sum_field("grid_import_today", "todayImport")
        today_export = _sum_field("grid_export_today", "todayExport")

        total_yield = _sum_field("pv_energy_total", "totalYielding")
        total_charge = _sum_field("charge_energy_total", "totalCharging")
        total_discharge = _sum_field("discharge_energy_total", "totalDischarging")
        total_import = _sum_field("grid_import_total", "totalImport")
        total_export = _sum_field("grid_export_total", "totalExport")

        # Usage via energy balance.  Per-inverter ``load_energy_today`` (now the
        # real Eload register, reg 171) is not a reliable parallel-group
        # consumption source, and the firmware Eload counter is per-unit
        # inconsistent (eg4-05k/eg4-8oq).  Energy balance is the correct formula:
        #   usage = yield + discharge + import - charge - export
        # See: eg4_web_monitor issue #163
        today_usage = today_yield + today_discharge + today_import - today_charge - today_export
        total_usage = total_yield + total_discharge + total_import - total_charge - total_export
        for prefix in ("today", "total"):
            field_name = f"{prefix}Usage"
            provenance[field_name] = derived_provenance(
                source_id,
                (
                    provenance[f"{prefix}{component}"]
                    for component in ("Yielding", "Discharging", "Import", "Charging", "Export")
                ),
                field_name=field_name,
            )

        return EnergyInfoModel(
            success=True,
            provenance=provenance,
            todayYielding=today_yield,
            todayCharging=today_charge,
            todayDischarging=today_discharge,
            todayImport=today_import,
            todayExport=today_export,
            todayUsage=today_usage,
            totalYielding=total_yield,
            totalCharging=total_charge,
            totalDischarging=total_discharge,
            totalImport=total_import,
            totalExport=total_export,
            totalUsage=total_usage,
        )

    async def _fetch_energy_data(self, serial_number: str) -> None:
        """Fetch parallel group energy data.

        Prefers computing from local inverter transport data when available,
        falling back to the cloud API. This eliminates a cloud API call in
        hybrid and local-only modes.

        Args:
            serial_number: Serial number of first inverter in group.
        """
        import logging

        _logger = logging.getLogger(__name__)

        # Prefer local computation from inverter transport data
        if self._has_local_energy():
            self._energy = self._compute_energy_from_inverters()
            _logger.debug(
                "Parallel group %s energy computed from local inverters: todayYielding=%s",
                self.name,
                self._energy.todayYielding,
            )
            return

        from pylxpweb.exceptions import LuxpowerAPIError, LuxpowerConnectionError

        try:
            self._energy = await self._client.api.devices.get_parallel_energy(serial_number)
            _logger.debug(
                "Parallel group %s energy data fetched from cloud: todayYielding=%s",
                self.name,
                self._energy.todayYielding if self._energy else None,
            )
        except (LuxpowerAPIError, LuxpowerConnectionError) as e:
            # Keep existing cached data on error, but log the failure
            _logger.warning(
                "Failed to fetch parallel group %s energy data: %s",
                self.name,
                e,
            )

    async def get_combined_energy(self) -> dict[str, float]:
        """Get combined energy statistics for all inverters in group.

        Uses the parallel group energy endpoint which returns aggregate data
        for the entire parallel group instead of summing individual inverters.

        Returns:
            Dictionary with 'today_kwh' and 'lifetime_kwh' totals.

        Raises:
            ValueError: If no inverters in the group to query
        """
        if not self.inverters:
            return {
                "today_kwh": 0.0,
                "lifetime_kwh": 0.0,
            }

        # Use first inverter serial to query parallel group energy
        # The API returns aggregate data for the entire group
        first_serial = self.inverters[0].serial_number
        energy_info = await self._client.api.devices.get_parallel_energy(first_serial)

        # Energy values are in units of 0.1 kWh, divide by 10 for kWh
        return {
            "today_kwh": energy_info.todayYielding / 10,
            "lifetime_kwh": energy_info.totalYielding / 10,
        }

    # ===========================================
    # Energy Properties - Today
    # ===========================================
    # Daily energy values reset at midnight (API server time).
    # The client automatically invalidates cache on hour boundaries
    # to minimize stale data, but cannot control API reset timing.

    @property
    def energy_provenance(self) -> dict[str, EnergyProvenance]:
        """Return provenance keyed by public daily and lifetime energy properties.

        Derived entries retain every component's original source and acquisition
        time. Missing contributor evidence remains unknown; neither aggregation
        nor property access supplies a new timestamp or infers a shared counter day.
        An empty mapping means no accepted energy snapshot exists.
        """
        if self._energy is None:
            return {}
        source_id = f"parallel:{self.first_device_serial}:{self.name}"
        return {
            f"{prefix}_{name}": self._energy.provenance.get(f"{prefix}{api_name}")
            or unknown_provenance(source_id, field_name=f"{prefix}{api_name}")
            for prefix in ("today", "total")
            for name, api_name in (
                ("yielding", "Yielding"),
                ("charging", "Charging"),
                ("discharging", "Discharging"),
                ("import", "Import"),
                ("export", "Export"),
                ("usage", "Usage"),
            )
        }

    @property
    def today_yielding(self) -> float:
        """Get today's PV generation in kWh.

        This value resets daily at midnight (API-controlled timing).
        The client invalidates cache on hour boundaries, but values
        shortly after midnight may reflect stale API data.

        For Home Assistant: Use SensorStateClass.TOTAL_INCREASING
        to let HA's statistics handle resets automatically.

        Returns:
            Today's yielding (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayYielding", self._energy.todayYielding, to_kwh=True)

    @property
    def today_charging(self) -> float:
        """Get today's battery charging energy in kWh.

        Returns:
            Today's charging (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayCharging", self._energy.todayCharging, to_kwh=True)

    @property
    def today_discharging(self) -> float:
        """Get today's battery discharging energy in kWh.

        Returns:
            Today's discharging (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayDischarging", self._energy.todayDischarging, to_kwh=True)

    @property
    def today_import(self) -> float:
        """Get today's grid import energy in kWh.

        Returns:
            Today's import (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayImport", self._energy.todayImport, to_kwh=True)

    @property
    def today_export(self) -> float:
        """Get today's grid export energy in kWh.

        Returns:
            Today's export (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayExport", self._energy.todayExport, to_kwh=True)

    @property
    def today_usage(self) -> float:
        """Get today's energy usage in kWh.

        Returns:
            Today's usage (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("todayUsage", self._energy.todayUsage, to_kwh=True)

    # ===========================================
    # Energy Properties - Total (Lifetime)
    # ===========================================

    @property
    def total_yielding(self) -> float:
        """Get total lifetime PV generation in kWh.

        Returns:
            Total yielding (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalYielding", self._energy.totalYielding, to_kwh=True)

    @property
    def total_charging(self) -> float:
        """Get total lifetime battery charging energy in kWh.

        Returns:
            Total charging (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalCharging", self._energy.totalCharging, to_kwh=True)

    @property
    def total_discharging(self) -> float:
        """Get total lifetime battery discharging energy in kWh.

        Returns:
            Total discharging (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalDischarging", self._energy.totalDischarging, to_kwh=True)

    @property
    def total_import(self) -> float:
        """Get total lifetime grid import energy in kWh.

        Returns:
            Total import (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalImport", self._energy.totalImport, to_kwh=True)

    @property
    def total_export(self) -> float:
        """Get total lifetime grid export energy in kWh.

        Returns:
            Total export (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalExport", self._energy.totalExport, to_kwh=True)

    @property
    def total_usage(self) -> float:
        """Get total lifetime energy usage in kWh.

        Returns:
            Total usage (÷10 for kWh), or 0.0 if no data.
        """
        if self._energy is None:
            return 0.0
        from pylxpweb.constants import scale_energy_value

        return scale_energy_value("totalUsage", self._energy.totalUsage, to_kwh=True)

    # ===========================================
    # Aggregate Power Properties
    # ===========================================
    # These properties aggregate power values from all inverters in the group.
    # Computed from each inverter's runtime data, not from a single API call.

    @property
    def pv_total_power(self) -> int:
        """Get total PV power across all inverters in watts.

        Aggregates pv_total_power from all inverters.

        Returns:
            Total PV power in watts, or 0 if no data.
        """
        total = 0
        for inverter in self.inverters:
            pv = inverter.pv_total_power
            if pv is not None:
                total += pv
        return total

    @property
    def inverter_power(self) -> int:
        """Get total inverter output power across all inverters in watts.

        Aggregates inverter_power (Pinv) from all inverters.

        Returns:
            Total inverter output power in watts, or 0 if no data.
        """
        total = 0
        for inverter in self.inverters:
            power = inverter.inverter_power
            if power is not None:
                total += power
        return total

    @property
    def grid_power(self) -> int:
        """Get net grid power across all inverters in watts.

        Positive = importing from grid, negative = exporting to grid.

        Calculated as: Ptouser - Ptogrid (import - export) per inverter.

        Returns:
            Net grid power in watts, or 0 if no data.
        """
        total = 0
        for inverter in self.inverters:
            import_power = inverter.power_to_user or 0
            export_power = inverter.power_to_grid or 0
            total += import_power - export_power
        return total

    @property
    def load_power(self) -> int:
        """Get total load power (user consumption) across all inverters in watts.

        Calculated from energy balance:
            Load = PV + Discharge - Charge + Grid_import - Grid_export

        Returns:
            Total load consumption in watts, or 0 if no data.
        """
        pv = self.pv_total_power
        discharge = self.battery_discharge_power
        charge = self.battery_charge_power
        grid_import = 0
        grid_export = 0
        for inverter in self.inverters:
            grid_import += inverter.power_to_user or 0
            grid_export += inverter.power_to_grid or 0
        return pv + discharge - charge + grid_import - grid_export

    @property
    def eps_power(self) -> int:
        """Get total EPS (backup) power across all inverters in watts.

        Aggregates eps_power from all inverters.

        Returns:
            Total EPS power in watts, or 0 if no data.
        """
        total = 0
        for inverter in self.inverters:
            eps = inverter.eps_power
            if eps is not None:
                total += eps
        return total

    @property
    def grid_import_power(self) -> int:
        """Get total grid import power across all inverters in watts.

        Aggregates power_to_user (Ptouser) from all inverters.

        Returns:
            Total grid import power in watts, or 0 if no data.
        """
        total = 0
        for inverter in self.inverters:
            import_power = inverter.power_to_user
            if import_power is not None:
                total += import_power
        return total

    @property
    def grid_export_power(self) -> int:
        """Get total grid export power across all inverters in watts.

        Aggregates power_to_grid (Ptogrid) from all inverters.

        Returns:
            Total grid export power in watts, or 0 if no data.
        """
        total = 0
        for inverter in self.inverters:
            export_power = inverter.power_to_grid
            if export_power is not None:
                total += export_power
        return total

    @property
    def consumption_power(self) -> int:
        """Get total consumption power across all inverters in watts.

        Calculated from full energy balance:
            consumption = pv + battery_power + grid_import - grid_export

        Where battery_power is signed (positive = discharging, negative = charging).
        This represents the total household consumption, clamped to >= 0.

        Returns:
            Total consumption power in watts (>= 0).
        """
        pv = self.pv_total_power
        grid_import = self.grid_import_power
        grid_export = self.grid_export_power
        # Battery power: discharge adds to available power, charge subtracts
        battery_power = self.battery_discharge_power - self.battery_charge_power
        return max(0, pv + battery_power + grid_import - grid_export)

    # ===========================================
    # Aggregate Battery Properties
    # ===========================================
    # These properties aggregate battery data from all inverters in the group.
    # Data is calculated from each inverter's battery_bank, which uses
    # transport data (Modbus/Dongle) when available, falling back to cloud API.

    @property
    def battery_charge_power(self) -> int:
        """Get total battery charging power across all inverters in watts.

        Aggregates charge_power from all inverters' battery banks.

        Returns:
            Total charging power in watts, or 0 if no battery data.
        """
        total = 0
        for inverter in self.inverters:
            if inverter.battery_bank:
                total += inverter.battery_bank.charge_power or 0
        return total

    @property
    def battery_discharge_power(self) -> int:
        """Get total battery discharging power across all inverters in watts.

        Aggregates discharge_power from all inverters' battery banks.

        Returns:
            Total discharging power in watts, or 0 if no battery data.
        """
        total = 0
        for inverter in self.inverters:
            if inverter.battery_bank:
                total += inverter.battery_bank.discharge_power or 0
        return total

    @property
    def battery_power(self) -> int:
        """Get net battery power across all inverters in watts.

        Positive = charging, negative = discharging.
        Aggregates battery_power from all inverters' battery banks.

        Returns:
            Net battery power in watts, or 0 if no battery data.
        """
        total = 0
        for inverter in self.inverters:
            if inverter.battery_bank and inverter.battery_bank.battery_power is not None:
                total += inverter.battery_bank.battery_power
        return total

    @staticmethod
    def _shares_battery(inverter: Any) -> bool:
        """Whether the inverter's Share Battery setting (FUNC_BAT_SHARED) is on.

        Unknown (no parameters loaded, or no such key) is treated as not shared:
        a missing capacity alone is not evidence of a shared bank.
        """
        params = getattr(inverter, "parameters", None)
        if not isinstance(params, dict):
            return False
        value = params.get("FUNC_BAT_SHARED")
        if not isinstance(value, (bool, int, str)):
            return False
        return str(value).strip().lower() in {"1", "true", "on"}

    @property
    def battery_soc(self) -> float:
        """Get the group state of charge across all battery banks.

        Members take part when their bank reports a valid SOC (0-100), including
        0 % (an empty independent bank must pull the group down). A member whose
        Share Battery setting (``FUNC_BAT_SHARED``) is on *and* whose bank
        reports no capacity is a shared-bank secondary; its reading duplicates
        the bank it shares, so it is left out as long as another member remains.
        Without that setting no member is excluded.

        When every participating bank reports a capacity, SOC is the
        capacity-weighted average of the members' current SOC readings:
        sum(soc * max_capacity) / sum(max_capacity). Weighting the SOC reading
        directly keeps the result on the same (freshest) sample the members
        report, instead of a separately cached remaining-capacity figure.

        When any participating bank reports no capacity (``max_capacity`` of
        0, e.g. a cloud ``maxBatteryCharge`` of 0), weighting would give that
        bank a weight of zero and the group SOC would silently become the SOC
        of the remaining banks (eg4_web_monitor#725: two off-grid inverters
        with separate banks, one reporting 0 Ah, showed the other bank's 93 %
        instead of the portal's 76 %). In that case the group SOC is the simple
        average of the participating banks' SOC readings.

        Returns:
            Group SOC percentage (0-100), or 0.0 if no member has a usable
            SOC reading.
        """
        participants: list[tuple[float, float, bool]] = []
        for inverter in self.inverters:
            bank = inverter.battery_bank
            if not bank:
                continue
            soc = bank.soc
            if soc is None or not 0 <= soc <= 100:
                continue
            max_cap = float(bank.max_capacity or 0)
            secondary = max_cap <= 0 and self._shares_battery(inverter)
            participants.append((float(soc), max_cap, secondary))

        independent = [p for p in participants if not p[2]]
        if independent:
            participants = independent
        if not participants:
            return 0.0

        if all(max_cap > 0 for _, max_cap, _ in participants):
            weighted = sum(soc * max_cap for soc, max_cap, _ in participants)
            total_max = sum(max_cap for _, max_cap, _ in participants)
            return round(weighted / total_max, 1)

        return round(sum(soc for soc, _, _ in participants) / len(participants), 1)

    @property
    def battery_max_capacity(self) -> int:
        """Get total maximum battery capacity across all inverters in Ah.

        Aggregates max_capacity from all inverters' battery banks.

        Returns:
            Total maximum capacity in Ah, or 0 if no battery data.
        """
        total = 0
        for inverter in self.inverters:
            if inverter.battery_bank:
                total += inverter.battery_bank.max_capacity or 0
        return total

    @property
    def battery_current_capacity(self) -> float:
        """Get total current battery capacity across all inverters in Ah.

        Aggregates current_capacity from all inverters' battery banks.

        Returns:
            Total current capacity in Ah, or 0.0 if no battery data.
        """
        total = 0.0
        for inverter in self.inverters:
            if inverter.battery_bank:
                total += inverter.battery_bank.current_capacity or 0
        return round(total, 1)

    @property
    def battery_voltage(self) -> float | None:
        """Get average battery voltage across all inverters.

        Returns the average voltage from all battery banks. Returns None
        if no battery data is available.

        Returns:
            Average battery voltage in volts, or None if no battery data.
        """
        voltages: list[float] = []
        for inverter in self.inverters:
            if inverter.battery_bank:
                voltage = inverter.battery_bank.voltage
                if voltage is not None and voltage > 0:
                    voltages.append(voltage)

        if voltages:
            return round(sum(voltages) / len(voltages), 1)
        return None

    @property
    def battery_count(self) -> int:
        """Get total number of batteries across all inverters.

        Aggregates battery_count from all inverters' battery banks.

        Returns:
            Total number of battery modules, or 0 if no battery data.
        """
        total = 0
        for inverter in self.inverters:
            if inverter.battery_bank:
                total += inverter.battery_bank.battery_count or 0
        return total

    @classmethod
    async def from_api_data(
        cls,
        client: LuxpowerClient,
        station: Station,
        group_data: dict[str, Any],
    ) -> ParallelGroup:
        """Factory method to create ParallelGroup from API data.

        Args:
            client: LuxpowerClient instance
            station: Parent station object
            group_data: API response data for parallel group

        Returns:
            ParallelGroup instance with devices loaded.
        """
        # Extract group info
        name = group_data.get("parallelGroup", "A")
        first_serial = group_data.get("parallelFirstDeviceSn", "")

        # Create group
        group = cls(
            client=client,
            station=station,
            name=name,
            first_device_serial=first_serial,
        )

        # Note: Inverters and MID device will be loaded by Station._load_devices()
        # This is because device creation requires model-specific inverter classes
        # which will be implemented in Phase 2

        return group
