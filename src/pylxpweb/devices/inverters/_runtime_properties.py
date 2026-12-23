"""Runtime properties mixin for BaseInverter.

This mixin provides properly-scaled property accessors for all runtime
sensor data from the inverter. All properties return typed, scaled values
with graceful None handling.

Properties prefer transport data (Modbus/Dongle) when available, falling
back to HTTP cloud data. Transport data uses InverterRuntimeData with
pythonic field names; cloud data uses InverterRuntime with raw API names.

Transport fields return None when a register read fails, allowing Home
Assistant to show "unavailable" state instead of recording false zeros.

Helper methods:

- ``_raw_float(transport_attr, http_field)`` — read a pre-scaled float.
- ``_raw_int(transport_attr, http_field)`` — read a pre-scaled int.
- ``_scaled_float(transport_attr, http_field)`` — read a float that
  needs ``scale_runtime_value()`` applied to the HTTP path.

Both factory methods on InverterRuntimeData (``from_modbus_registers()``)
and InverterRuntime (HTTP cloud API) are supported. Transport data is
already scaled; HTTP data uses ``scale_runtime_value()`` for fields that
need ÷10 or ÷100 conversion.

Properties are organized by category:
- PV (Solar Panel) Properties
- AC Grid Properties
- EPS (Emergency Power Supply) Properties
- Power Flow Properties
- Battery Properties
- Temperature Properties
- Bus Voltage Properties
- AC Couple & Generator Properties
- Consumption Properties
- Smart Load Properties (cloud-only)
- Status & Info Properties
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from pylxpweb.constants import DEVICE_TYPE_CODE_SNA_PRO_EU, derive_pv_current, scale_runtime_value
from pylxpweb.transports.data import BATTERY_TEMPERATURE_SENTINEL_C

from ._features import InverterFamily

if TYPE_CHECKING:
    from datetime import timedelta

    from pylxpweb.models import InverterRuntime
    from pylxpweb.transports.data import InverterRuntimeData

    from ._features import InverterFeatures

# With a local connection, a cloud-only value older than this is not shown as
# current: three times the slowest interval at which the cloud runtime is read.
_CLOUD_ONLY_MAX_AGE_SECONDS = 900.0


class InverterRuntimePropertiesMixin:
    """Mixin providing runtime property accessors for inverters."""

    _features: InverterFeatures
    _runtime: InverterRuntime | None
    _transport_runtime: InverterRuntimeData | None
    _cloud_runtime_monotonic: float | None
    _runtime_cache_ttl: timedelta

    if TYPE_CHECKING:

        @property
        def has_transport(self) -> bool: ...

    # ===========================================
    # Data Access Helpers
    # ===========================================

    def _raw_float(self, transport_attr: str, http_field: str) -> float | None:
        """Get a float value that is already scaled in both transport and HTTP.

        Use for HTTP fields that need NO scaling (e.g., power values stored
        as-is in the cloud API).  For fields that need scale_runtime_value(),
        use ``_scaled_float()`` instead.
        """
        tr = self._transport_runtime
        if tr is not None:
            val = getattr(tr, transport_attr, None)
            return float(val) if val is not None else None
        if self._runtime is None:
            return None
        val = getattr(self._runtime, http_field, None)
        return float(val) if val is not None else None

    def _raw_int(self, transport_attr: str, http_field: str) -> int | None:
        """Get an integer value that is already scaled in both transport and HTTP."""
        tr = self._transport_runtime
        if tr is not None:
            val = getattr(tr, transport_attr, None)
            return int(val) if val is not None else None
        if self._runtime is None:
            return None
        val = getattr(self._runtime, http_field, None)
        return int(val) if val is not None else None

    def _scaled_float(self, transport_attr: str, http_field: str) -> float | None:
        """Get a float value where the HTTP path needs scale_runtime_value().

        Transport data is already scaled by ``from_modbus_registers()``.
        HTTP data (InverterRuntime) stores raw API ints that need ÷10 or ÷100
        conversion via ``scale_runtime_value(http_field, raw_value)``.
        """
        tr = self._transport_runtime
        if tr is not None:
            val = getattr(tr, transport_attr, None)
            return float(val) if val is not None else None
        if self._runtime is None:
            return None
        raw = getattr(self._runtime, http_field, None)
        if raw is None:
            return None
        return scale_runtime_value(http_field, raw)

    # ===========================================
    # PV (Solar Panel) Properties
    # ===========================================

    @property
    def pv1_voltage(self) -> float | None:
        """Get PV string 1 voltage in volts."""
        return self._scaled_float("pv1_voltage", "vpv1")

    @property
    def pv2_voltage(self) -> float | None:
        """Get PV string 2 voltage in volts."""
        return self._scaled_float("pv2_voltage", "vpv2")

    @property
    def pv3_voltage(self) -> float | None:
        """Get PV string 3 voltage in volts (if available)."""
        return self._scaled_float("pv3_voltage", "vpv3")

    @property
    def pv1_power(self) -> int | None:
        """Get PV string 1 power in watts."""
        return self._raw_int("pv1_power", "ppv1")

    @property
    def pv2_power(self) -> int | None:
        """Get PV string 2 power in watts."""
        return self._raw_int("pv2_power", "ppv2")

    @property
    def pv3_power(self) -> int | None:
        """Get PV string 3 power in watts (if available)."""
        return self._raw_int("pv3_power", "ppv3")

    @property
    def pv4_voltage(self) -> float | None:
        """Get PV string 4 voltage in volts (V23 extended, >3-string models)."""
        return self._scaled_float("pv4_voltage", "vpv4")

    @property
    def pv5_voltage(self) -> float | None:
        """Get PV string 5 voltage in volts (V23 extended, >3-string models)."""
        return self._scaled_float("pv5_voltage", "vpv5")

    @property
    def pv6_voltage(self) -> float | None:
        """Get PV string 6 voltage in volts (V23 extended, >3-string models)."""
        return self._scaled_float("pv6_voltage", "vpv6")

    @property
    def pv4_power(self) -> int | None:
        """Get PV string 4 power in watts (V23 extended, >3-string models)."""
        return self._raw_int("pv4_power", "ppv4")

    @property
    def pv5_power(self) -> int | None:
        """Get PV string 5 power in watts (V23 extended, >3-string models)."""
        return self._raw_int("pv5_power", "ppv5")

    @property
    def pv6_power(self) -> int | None:
        """Get PV string 6 power in watts (V23 extended, >3-string models)."""
        return self._raw_int("pv6_power", "ppv6")

    @property
    def pv_total_power(self) -> int | None:
        """Get total PV power from all strings in watts."""
        return self._raw_int("pv_total_power", "ppv")

    # PV string currents are DERIVED (I = P / V): EG4 firmware exposes no
    # PV-current register and the cloud API no PV-current field, so these read
    # the string's own power/voltage properties — which already resolve the
    # transport (Modbus) value when present, else the cloud value — and divide.
    @property
    def pv1_current(self) -> float | None:
        """Get PV string 1 current in amps (derived from power / voltage)."""
        return derive_pv_current(self.pv1_power, self.pv1_voltage)

    @property
    def pv2_current(self) -> float | None:
        """Get PV string 2 current in amps (derived from power / voltage)."""
        return derive_pv_current(self.pv2_power, self.pv2_voltage)

    @property
    def pv3_current(self) -> float | None:
        """Get PV string 3 current in amps (derived from power / voltage)."""
        return derive_pv_current(self.pv3_power, self.pv3_voltage)

    @property
    def pv4_current(self) -> float | None:
        """Get PV string 4 current in amps (V23 extended, >3-string models)."""
        return derive_pv_current(self.pv4_power, self.pv4_voltage)

    @property
    def pv5_current(self) -> float | None:
        """Get PV string 5 current in amps (V23 extended, >3-string models)."""
        return derive_pv_current(self.pv5_power, self.pv5_voltage)

    @property
    def pv6_current(self) -> float | None:
        """Get PV string 6 current in amps (V23 extended, >3-string models)."""
        return derive_pv_current(self.pv6_power, self.pv6_voltage)

    # ===========================================
    # AC Grid Properties
    # ===========================================

    @property
    def grid_voltage_r(self) -> float | None:
        """Get grid AC voltage phase R in volts."""
        return self._scaled_float("grid_voltage_r", "vacr")

    @property
    def grid_voltage_s(self) -> float | None:
        """Get grid AC voltage phase S in volts."""
        return self._scaled_float("grid_voltage_s", "vacs")

    @property
    def grid_voltage_t(self) -> float | None:
        """Get grid AC voltage phase T in volts."""
        return self._scaled_float("grid_voltage_t", "vact")

    @property
    def grid_frequency(self) -> float | None:
        """Get grid AC frequency in Hz."""
        return self._scaled_float("grid_frequency", "fac")

    @property
    def power_factor(self) -> float | None:
        """Get power factor as a 0.0-1.0 ratio (negative indicates leading).

        Both sources share the same ratio scale: the Modbus reg-19 decode
        yields 0.0-1.0 (raw 1000 == unity), and the cloud ``pf`` field is
        already decoded to that same ratio (live-confirmed: reg 1000 -> cloud
        pf 1). Transport is preferred; cloud is used as a fallback so the value
        is available in pure-cloud mode too (issue #243).
        """
        if self._transport_runtime is not None:
            val = self._transport_runtime.power_factor
            if val is not None:
                return val
        if self._runtime is not None and self._runtime.pf is not None:
            return float(self._runtime.pf)
        return None

    # ===========================================
    # EPS (Emergency Power Supply) Properties
    # ===========================================

    @property
    def eps_voltage_r(self) -> float | None:
        """Get EPS voltage phase R in volts."""
        return self._scaled_float("eps_voltage_r", "vepsr")

    @property
    def eps_voltage_s(self) -> float | None:
        """Get EPS voltage phase S in volts."""
        if self._features.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return None
        return self._scaled_float("eps_voltage_s", "vepss")

    @property
    def eps_voltage_t(self) -> float | None:
        """Get EPS voltage phase T in volts."""
        if self._features.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return None
        return self._scaled_float("eps_voltage_t", "vepst")

    @property
    def eps_frequency(self) -> float | None:
        """Get EPS frequency in Hz."""
        return self._scaled_float("eps_frequency", "feps")

    @property
    def eps_power(self) -> int | None:
        """Get EPS power in watts."""
        return self._raw_int("eps_power", "peps")

    @property
    def eps_power_l1(self) -> int | None:
        """Get EPS L1 power in watts.

        Prefers direct register 129 read when available. Falls back to
        voltage-ratio computation for older firmware or GridBOSS setups.
        """
        if self._features.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return None
        if self._transport_runtime is not None:
            val = self._transport_runtime.eps_l1_power
            if val is not None:
                return val
            return self._compute_eps_leg_power("l1")
        if self._runtime is None:
            return 0
        return self._runtime.pEpsL1N

    @property
    def eps_power_l2(self) -> int | None:
        """Get EPS L2 power in watts.

        Prefers direct register 130 read when available. Falls back to
        voltage-ratio computation for older firmware or GridBOSS setups.
        """
        if self._features.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return None
        if self._transport_runtime is not None:
            val = self._transport_runtime.eps_l2_power
            if val is not None:
                return val
            return self._compute_eps_leg_power("l2")
        if self._runtime is None:
            return 0
        return self._runtime.pEpsL2N

    @property
    def eps_apparent_power_l1(self) -> int | None:
        """Get EPS L1 apparent power in VA (reg 131)."""
        if self._features.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return None
        return self._raw_int("eps_l1_apparent_power", "sEpsL1N")

    @property
    def eps_apparent_power_l2(self) -> int | None:
        """Get EPS L2 apparent power in VA (reg 132)."""
        if self._features.device_type_code == DEVICE_TYPE_CODE_SNA_PRO_EU:
            return None
        return self._raw_int("eps_l2_apparent_power", "sEpsL2N")

    def _compute_eps_leg_power(self, leg: str) -> int:
        """Compute per-leg EPS power from local transport data.

        Splits total eps_power proportionally by L1/L2 voltage. When both
        voltages are available, power is distributed by voltage ratio. When
        only one voltage is present, all power is attributed to that leg.

        Args:
            leg: "l1" or "l2"

        Returns:
            Estimated power for the requested leg in watts.
        """
        rt = self._transport_runtime
        if rt is None or rt.eps_power is None:
            return 0
        total = rt.eps_power
        v_l1 = rt.eps_l1_voltage
        v_l2 = rt.eps_l2_voltage
        if v_l1 and v_l2:
            v_sum = v_l1 + v_l2
            if v_sum > 0:
                ratio = v_l1 / v_sum if leg == "l1" else v_l2 / v_sum
                return int(total * ratio)
        # Single-leg or no voltage data: assume equal split
        if leg == "l1":
            return int(total / 2) if v_l2 else int(total)
        return int(total / 2) if v_l1 else int(total)

    # ===========================================
    # Power Flow Properties
    # ===========================================

    @property
    def power_to_grid(self) -> int | None:
        """Get power flowing to grid in watts."""
        return self._raw_int("power_to_grid", "pToGrid")

    @property
    def power_to_user(self) -> int | None:
        """Get power imported from grid in watts (Ptouser)."""
        return self._raw_int("load_power", "pToUser")

    @property
    def inverter_power(self) -> int | None:
        """Get inverter power in watts."""
        return self._raw_int("inverter_power", "pinv")

    @property
    def rectifier_power(self) -> int | None:
        """Get AC charging rectifier power (Prec) in watts.

        This is the power from grid used specifically for AC battery charging,
        NOT the total grid import power. See power_to_user for grid import.
        """
        return self._raw_int("rectifier_power", "prec")

    # ===========================================
    # Battery Properties
    # ===========================================

    @property
    def battery_voltage(self) -> float | None:
        """Get battery voltage in volts."""
        return self._scaled_float("battery_voltage", "vBat")

    @property
    def battery_charge_power(self) -> int | None:
        """Get battery charging power in watts."""
        return self._raw_int("battery_charge_power", "pCharge")

    @property
    def battery_discharge_power(self) -> int | None:
        """Get battery discharging power in watts."""
        return self._raw_int("battery_discharge_power", "pDisCharge")

    @property
    def battery_power(self) -> int | None:
        """Get net battery power in watts (positive = charging, negative = discharging)."""
        if self._transport_runtime is not None:
            charge = self._transport_runtime.battery_charge_power
            discharge = self._transport_runtime.battery_discharge_power
            if charge is None or discharge is None:
                return None
            return int(charge) - int(discharge)
        if self._runtime is None:
            return None
        return self._runtime.batPower

    @property
    def battery_temperature(self) -> int | None:
        """Get battery temperature in Celsius.

        The 0x7F (127) "no reading" sentinel emitted by inverters without a
        local battery temperature sensor (e.g. shared-battery secondaries,
        reg 96 = 0) is normalized to None (eg4_web_monitor#348): on the
        transport path via ``InverterRuntimeData.__post_init__``, and here for
        the pure-cloud path where ``_runtime`` is the raw ``InverterRuntime``.
        """
        value = self._raw_int("battery_temperature", "tBat")
        if value == BATTERY_TEMPERATURE_SENTINEL_C:
            return None
        return value

    @property
    def max_charge_current(self) -> float | None:
        """Get maximum charge current in amps."""
        return self._scaled_float("bms_charge_current_limit", "maxChgCurr")

    @property
    def max_discharge_current(self) -> float | None:
        """Get maximum discharge current in amps."""
        return self._scaled_float("bms_discharge_current_limit", "maxDischgCurr")

    # ===========================================
    # Temperature Properties
    # ===========================================

    @property
    def inverter_temperature(self) -> int | None:
        """Get inverter internal temperature in Celsius."""
        return self._raw_int("internal_temperature", "tinner")

    @property
    def radiator1_temperature(self) -> int | None:
        """Get radiator 1 temperature in Celsius."""
        return self._raw_int("radiator_temperature_1", "tradiator1")

    @property
    def radiator2_temperature(self) -> int | None:
        """Get radiator 2 temperature in Celsius."""
        return self._raw_int("radiator_temperature_2", "tradiator2")

    # ===========================================
    # Bus Voltage Properties
    # ===========================================

    @property
    def bus1_voltage(self) -> float | None:
        """Get bus 1 voltage in volts."""
        return self._scaled_float("bus_voltage_1", "vBus1")

    @property
    def bus2_voltage(self) -> float | None:
        """Get bus 2 voltage in volts."""
        return self._scaled_float("bus_voltage_2", "vBus2")

    # ===========================================
    # AC Couple & Generator Properties
    # ===========================================

    @property
    def _model_family(self) -> InverterFamily | None:
        """This device's detected family, or None when unresolved.

        ``UNKNOWN`` is reported as None: ``detect_features()`` returns the
        default WITHOUT raising when its parameter fetch fails, so UNKNOWN is
        what the pipeline emits for a device whose family could not be
        determined — never evidence of what the hardware is.
        """
        features = getattr(self, "_features", None)
        family = getattr(features, "model_family", None)
        if family is None or family is InverterFamily.UNKNOWN:
            return None
        return family  # type: ignore[no-any-return]

    @property
    def _is_offgrid_family(self) -> bool:
        """Whether this device is positively identified as EG4_OFFGRID."""
        return self._model_family is InverterFamily.EG4_OFFGRID

    @property
    def ac_couple_power(self) -> int:
        """Get AC coupled power in watts.

        Prefers register 153 (ac_couple_power) from local transport when
        available.  Cloud path uses the acCouplePower field.

        Falls back to register 123 ONLY for positively-identified EG4_HYBRID,
        where the two registers carry equivalent AC couple data.  The gate is
        POSITIVE rather than "not off-grid" because an unresolved family is not
        evidence of anything: register 123 is a free-running 1 Hz counter on
        EG4_OFFGRID (eg4_web_monitor#544, proven from a 12000XP's own firmware
        — the FC04 handler returns a word of ARM RAM that a timer task
        increments with no bound check), and regs 121/122/153 sit in a
        different read block from 123, so a partial read that lost 153 while
        keeping 123 would otherwise republish the counter as tens of kW of "AC
        couple power" on any device whose detection had not settled.  Register
        153 is confirmed present on the off-grid family anyway
        (eg4_web_monitor#196 measured I153=1409 W tracking cloud
        acCouplePower), so the fallback buys it nothing there.

        Known ambiguity: a missing reading returns 0, indistinguishable from a
        measured zero — pre-existing to this property's ``int`` contract.
        Widening to ``int | None`` is deferred to the next minor version.
        """
        if self._transport_runtime is not None:
            # Prefer reg 153 (ac_couple_power) — correct for all families
            val = self._transport_runtime.ac_couple_power
            if val is not None:
                return int(val)
            if self._model_family is not InverterFamily.EG4_HYBRID:
                return 0
            # Fall back to reg 123 — equivalent AC couple data on this family
            val = self._transport_runtime.generator_power
            return int(val) if val is not None else 0
        if self._runtime is None:
            return 0
        return self._runtime.acCouplePower

    @property
    def generator_voltage(self) -> float | None:
        """Get generator voltage in volts (input register 121)."""
        return self._scaled_float("generator_voltage", "genVolt")

    @property
    def generator_frequency(self) -> float | None:
        """Get generator frequency in Hz (input register 122)."""
        return self._scaled_float("generator_frequency", "genFreq")

    @property
    def generator_power(self) -> int | None:
        """Get generator power in watts (input register 123).

        Returns None on EG4_OFFGRID, where this register is NOT a measurement:
        it is a free-running 16-bit counter incremented once per second by the
        ARM comms processor and wrapping at 65536 — seconds since boot, not
        watts.  Proven from a 12000XP's own firmware (eg4_web_monitor#544): the
        FC04 handler reads a word of ARM-local RAM that a timer task
        increments with no bound check, and a whole-image writer audit found no
        DSP measurement path to it.  The reporting user saw 28,646 W with
        nothing connected to the GEN port.

        No substitute exists on that family — registers 188/189 are
        unimplemented and no dedicated generator-power register has been
        identified.  Generator voltage/frequency (regs 121/122) ARE genuine
        there and read 0 when nothing is attached.
        """
        if self._is_offgrid_family:
            return None
        return self._raw_int("generator_power", "genPower")

    @property
    def is_using_generator(self) -> bool:
        """Whether the generator input is currently energised.

        Derived from the GEN terminal's own voltage and frequency (regs
        121/122).  A 12000XP firmware trace shows real measurements there; both
        EG4 families read 0 with nothing attached.  Deliberately NOT from
        generator_power, which was the previous implementation and is wrong on
        both families: on EG4_OFFGRID reg 123 is a 1 Hz counter, so `> 0`
        latched True until the 16-bit wrap;
        on EG4_HYBRID reg 123 reports whatever crosses the multiplexed GEN
        terminal, including AC-coupled PV, so it read True with no generator
        present (eg4_web_monitor#544).

        Means "GEN input is energised", not "drawing power" — a generator that
        is running but unloaded still answers True.

        The portal's own ``_12KUsingGenerator`` flag is used only when there is
        no local transport at all (pure CLOUD, where the measurements are
        always present anyway since ``genVolt``/``genFreq`` are non-optional
        ints defaulting to 0).  A transport-backed device whose regs 121/122
        went missing on a partial read answers False rather than consulting it:
        in HYBRID the cloud ``_runtime`` can be minutes old, or a setup-time
        snapshot for families that don't refresh it, and presenting it as
        current state would be worse than reporting nothing.

        CAVEAT: regs 121/122 are established as genuine on EG4_HYBRID and read
        0 with nothing attached on EG4_OFFGRID, but no capture of an ACTIVE
        generator on the off-grid family exists yet — so the True direction is
        unverified there.  If they turn out to be stubs on that platform this
        property would be permanently False for it; eg4_web_monitor#544 has an
        open request to the reporter for a generator-running capture.
        """
        voltage = self.generator_voltage
        frequency = self.generator_frequency
        if voltage is not None and frequency is not None:
            return bool(voltage > 0 and frequency > 0)
        if self._transport_runtime is not None or self._runtime is None:
            return False
        return self._runtime._12KUsingGenerator

    # ===========================================
    # BMS Permission/Request Flags (reg 95 bitmap / cloud bmsCharge, issue #232)
    # ===========================================

    @property
    def bms_allow_charge(self) -> bool | None:
        """Whether the BMS currently permits charging.

        Local: input register 95 bit ``0x01`` (decoded by the transport).
        Cloud: ``RuntimeInfo.bmsCharge``.  Cleared when the bank is full.
        """
        if self._transport_runtime is not None:
            return self._transport_runtime.bms_allow_charge
        if self._runtime is None:
            return None
        return self._runtime.bmsCharge

    @property
    def bms_allow_discharge(self) -> bool | None:
        """Whether the BMS currently permits discharging.

        Local: input register 95 bit ``0x02``.  Cloud: ``RuntimeInfo.bmsDischarge``.
        Cleared when the bank is empty.
        """
        if self._transport_runtime is not None:
            return self._transport_runtime.bms_allow_discharge
        if self._runtime is None:
            return None
        return self._runtime.bmsDischarge

    @property
    def bms_force_charge(self) -> bool | None:
        """Whether the BMS is requesting a full/calibration charge.

        Local: input register 95 bit ``0x20``.  Cloud:
        ``RuntimeInfo.bmsForceCharge``.  Set when the BMS wants a full charge to
        recalibrate (useful for banks normally held below 100%).
        """
        if self._transport_runtime is not None:
            return self._transport_runtime.bms_force_charge
        if self._runtime is None:
            return None
        return self._runtime.bmsForceCharge

    # ===========================================
    # US Split-Phase Per-Leg Properties (regs 195-204)
    # ===========================================

    @property
    def generator_l1_voltage(self) -> float | None:
        """Get generator L1 voltage in volts (reg 195)."""
        return self._scaled_float("generator_l1_voltage", "genVoltL1")

    @property
    def generator_l2_voltage(self) -> float | None:
        """Get generator L2 voltage in volts (reg 196)."""
        return self._scaled_float("generator_l2_voltage", "genVoltL2")

    @property
    def inverter_power_l1(self) -> int | None:
        """Get inverter power L1 in watts (reg 197)."""
        return self._raw_int("inverter_power_l1", "pinvL1")

    @property
    def inverter_power_l2(self) -> int | None:
        """Get inverter power L2 in watts (reg 198)."""
        return self._raw_int("inverter_power_l2", "pinvL2")

    @property
    def rectifier_power_l1(self) -> int | None:
        """Get rectifier power L1 in watts (reg 199)."""
        return self._raw_int("rectifier_power_l1", "precL1")

    @property
    def rectifier_power_l2(self) -> int | None:
        """Get rectifier power L2 in watts (reg 200)."""
        return self._raw_int("rectifier_power_l2", "precL2")

    @property
    def grid_export_power_l1(self) -> int | None:
        """Get grid export power L1 in watts (reg 201)."""
        return self._raw_int("grid_export_power_l1", "pToGridL1")

    @property
    def grid_export_power_l2(self) -> int | None:
        """Get grid export power L2 in watts (reg 202)."""
        return self._raw_int("grid_export_power_l2", "pToGridL2")

    @property
    def grid_import_power_l1(self) -> int | None:
        """Get grid import power L1 in watts (reg 203)."""
        return self._raw_int("grid_import_power_l1", "pToUserL1")

    @property
    def grid_import_power_l2(self) -> int | None:
        """Get grid import power L2 in watts (reg 204)."""
        return self._raw_int("grid_import_power_l2", "pToUserL2")

    # ===========================================
    # Consumption Properties
    # ===========================================

    @property
    def consumption_power(self) -> int | None:
        """Get consumption power in watts.

        For HTTP data, uses the server-computed consumptionPower field —
        except on the EG4 Off-Grid family, where the cloud does not populate
        consumptionPower (it would read a false 0 under load) and the
        authoritative figure is the backup-path split:
            consumption = epsLoadPower + smartLoadPower + gridLoadPower
        (live-confirmed on a 6000XP, GH eg4_web_monitor#226: the split is
        what keeps the Loads sensor honest during a hybrid link-down
        cloud-fallback window).

        For local transport data (Modbus/Dongle), computes from energy balance:
            consumption = pv + battery_power + grid_import - grid_export

        Where battery_power is signed (positive = discharging, negative = charging).
        This accounts for all power sources (PV, battery, grid) flowing to loads.

        The result is clamped to >= 0 to avoid negative values during edge cases.
        """
        if self._transport_runtime is not None:
            pv = self._transport_runtime.pv_total_power
            grid_import = self._transport_runtime.power_from_grid
            grid_export = self._transport_runtime.power_to_grid
            # Battery power: positive = discharging (adds to consumption)
            # negative = charging (subtracts from consumption)
            bat_discharge = self._transport_runtime.battery_discharge_power
            bat_charge = self._transport_runtime.battery_charge_power

            if all(v is None for v in [pv, grid_import, grid_export, bat_discharge, bat_charge]):
                return None

            # Full energy balance: consumption = pv + battery_power + grid_import - grid_export
            battery_power = int(bat_discharge or 0) - int(bat_charge or 0)
            grid_in = int(grid_import or 0)
            grid_out = int(grid_export or 0)
            consumption = int(pv or 0) + battery_power + grid_in - grid_out
            return max(0, consumption)
        if self._runtime is None:
            return None
        features = getattr(self, "_features", None)
        if features is not None and features.model_family is InverterFamily.EG4_OFFGRID:
            return (
                self._runtime.epsLoadPower
                + self._runtime.smartLoadPower
                + self._runtime.gridLoadPower
            )
        return self._runtime.consumptionPower

    @property
    def total_load_power(self) -> int | None:
        """Get total load power in watts.

        Deprecated: use consumption_power instead, which returns the same data.
        """
        return self.consumption_power

    # ===========================================
    # Smart Load Properties (cloud-only)
    # ===========================================
    # The EG4 Off-Grid family (6000XP/12000XP) can repurpose the GEN terminal
    # as a smart-load output.  The cloud splits the backup-path output into
    # smartLoadPower (GEN port) + epsLoadPower (EPS loads) + gridLoadPower,
    # while peps / pEpsL1N / pEpsL2N carry the COMBINED backup output
    # (live-confirmed on a 6000XP: peps 3371 W = smartLoadPower 2999 W +
    # epsLoadPower 365 W, GH eg4_web_monitor#222).
    #
    # No Modbus input register is validated for these values on the off-grid
    # family — the 18kPV firmware RE names input reg 232 "smart_load_power",
    # but it has never been observed non-zero and the off-grid firmware is a
    # different codebase.  These properties therefore intentionally read the
    # HTTP runtime even when a local transport is attached (HYBRID
    # supplemental data) instead of using the transport-first helpers.
    # Freshness in hybrid: BaseInverter.refresh() schedules a supplemental
    # _fetch_runtime_http() for EG4_OFFGRID devices with a healthy transport
    # (see _wants_hybrid_supplemental_runtime), so _runtime tracks the cloud
    # on the runtime TTL instead of freezing at its setup-time snapshot.
    # EG4_HYBRID reads it every 5 minutes (see _start_hybrid_cloud_runtime_read,
    # eg4_web_monitor#858).  With a transport attached, a value that is too old
    # or was never read is None, never an old value that looks current.

    @property
    def _cloud_only_runtime(self) -> InverterRuntime | None:
        """The cloud runtime for fields without a local register, or None if too old.

        Without a transport the cloud runtime is the only source, and its age
        is the caller's concern, as for every other value.
        """
        if not self.has_transport:
            return self._runtime
        read_at = self._cloud_runtime_monotonic
        if read_at is None:
            return None
        max_age = max(_CLOUD_ONLY_MAX_AGE_SECONDS, 3 * self._runtime_cache_ttl.total_seconds())
        return self._runtime if time.monotonic() - read_at <= max_age else None

    @property
    def smart_load_power(self) -> int | None:
        """Get smart load (GEN port) output power in watts.

        Cloud-only field (``smartLoadPower``): no validated local register
        exists on the EG4 Off-Grid family, so this reads the HTTP runtime
        even in HYBRID mode.

        Returns:
            Smart load power in watts, or None when cloud runtime data is
            unavailable (for example pure-LOCAL operation) or, with a local
            connection, more than 15 minutes old.
        """
        runtime = self._cloud_only_runtime
        return None if runtime is None else runtime.smartLoadPower

    @property
    def grid_load_power(self) -> int | None:
        """Get grid-side load power in watts.

        Cloud-only field (``gridLoadPower``): no validated local register
        exists on the EG4 Off-Grid family, so this reads the HTTP runtime
        even in HYBRID mode.

        Returns:
            Grid load power in watts, or None when cloud runtime data is
            unavailable (for example pure-LOCAL operation) or, with a local
            connection, more than 15 minutes old.
        """
        runtime = self._cloud_only_runtime
        return None if runtime is None else runtime.gridLoadPower

    @property
    def eps_load_power(self) -> int | None:
        """Get EPS-loads output power in watts.

        Cloud-only field (``epsLoadPower``): the EPS-loads subset of the
        backup-path output. Distinct from the COMBINED backup figures — ``peps``
        / ``pEpsL1N`` / ``pEpsL2N`` (and their Modbus counterparts, input
        registers 129/130) carry the combined backup output, verified as the
        summed legs in eg4_web_monitor#335. On the EG4 Off-Grid family the cloud
        splits that combined output into ``smartLoadPower`` (GEN port) +
        ``epsLoadPower`` (EPS loads) + ``gridLoadPower``, the same identity that
        feeds :attr:`consumption_power` (live-confirmed on a 6000XP: peps
        3371 W = smartLoadPower 2999 W + epsLoadPower 365 W, GH
        eg4_web_monitor#222). There is therefore no validated local register for
        the EPS-loads subset alone, so this reads the HTTP runtime even in
        HYBRID mode — mirroring :attr:`smart_load_power` / :attr:`grid_load_power`.

        Returns:
            EPS load power in watts, or None when cloud runtime data is
            unavailable (for example pure-LOCAL operation) or, with a local
            connection, more than 15 minutes old.
        """
        runtime = self._cloud_only_runtime
        return None if runtime is None else runtime.epsLoadPower

    # ===========================================
    # Status & Info Properties
    # ===========================================

    @property
    def firmware_version(self) -> str:
        """Get firmware version."""
        if self._runtime is None:
            return ""
        return self._runtime.fwCode

    @property
    def status(self) -> int | None:
        """Get inverter status code."""
        return self._raw_int("device_status", "status")

    @property
    def status_text(self) -> str:
        """Get inverter status as text."""
        if self._runtime is None:
            return ""
        return self._runtime.statusText

    @property
    def is_lost(self) -> bool:
        """Check if inverter connection is lost."""
        if self._transport_runtime is not None:
            return False  # Transport connected = not lost
        if self._runtime is None:
            return True  # No data means lost
        return self._runtime.lost

    @property
    def power_rating(self) -> str:
        """Get power rating text (e.g., "16kW")."""
        if self._runtime is None:
            return ""
        return self._runtime.powerRatingText

    @property
    def power_rating_text(self) -> str:
        """Power rating text (alias of :attr:`power_rating`).

        Mirrors the cloud ``powerRatingText`` field name so consumers mapping
        the device by that attribute resolve a real value instead of None.
        """
        return self.power_rating

    @property
    def has_runtime_data(self) -> bool:
        """Whether any runtime data (cloud or transport) is currently loaded."""
        return self._runtime is not None or self._transport_runtime is not None
