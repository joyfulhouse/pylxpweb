# Home Assistant and optional Modbus dependencies

Install `pylxpweb[modbus-connection]` for TCP and serial transports using the
optional backend. This extra does not install aioesphomeapi. Install
`pylxpweb[esphome]` for `esphome://` ports; it includes the Modbus backend and
serialx's ESPHome dependencies. Existing ESPHome users must select this extra
when upgrading. Backend selection remains automatic for ESPHome URLs.

## Released Home Assistant versions

Releases after 0.10.0b20 support Home Assistant 2026.11.0 and newer, the
minimum of the eg4_web_monitor integration. The `modbus-connection` extra
requires tmodbus 1.1.0 and modbus-connection 4.12.7, which HA 2026.10.x does
not install. Releases 0.10.0b14 through 0.10.0b20 keep their published
2026.10.0 support. Library 0.10.0b13 and integration 3.5.1-beta.20 retain
their published requirements. Standalone Python 3.13 support is unchanged.

The CI matrix fetches each release's actual `package_constraints.txt`, Modbus
integration manifest, and the aioesphomeapi requirement from the ESPHome
manifest. It co-installs Home Assistant and pylxpweb under those constraints,
checks the installed dependency graph, and runs the transport tests on Python
3.14 (these HA releases require Python >=3.14.2).

| HA release | serialx | pymodbus | modbus-connection | tmodbus | aioesphomeapi |
| --- | --- | --- | --- | --- | --- |
| 2026.11.0 | 1.15.1 | 3.13.1 | 4.12.7 | 1.1.0 | 46.25.0 |
| 2026.12.2 | 1.15.1 | 3.13.1 | 4.12.8 | 1.1.0 | 46.30.0 |

Both rows were verified against released sources on 2026-12-18 (HA's
`package_constraints.txt` and the Modbus and ESPHome integration manifests).
serialx 1.15.1 declares an ESPHome minimum of aioesphomeapi 46.21.0, which
both HA pins satisfy. Earlier serialx releases have different, version-specific
aioesphomeapi floors; the earlier changelog's floors remain correct for them.

## Host-owned units

Home Assistant 2026.9+ exposes `async_get_unit` as a synchronous callback;
do not await it. Acquire a unit once during entry setup and pass it to the
transport. Home Assistant registers its release callback on the config entry.

```python
from homeassistant.components.modbus import async_get_unit
from modbus_connection import ModbusTcpParams
from pylxpweb.transports.modbus import ModbusTransport

unit = async_get_unit(hass, entry, ModbusTcpParams(host=host, port=502), unit_id)
transport = ModbusTransport(host=host, port=502, serial=serial, unit=unit)
await transport.connect()
```

Transport connect does not dial a borrowed unit. Reads open the host's link
lazily; transport disconnect leaves it available to other consumers. The last
Home Assistant entry unload closes the connection. The installed-HA CI test
calls the real `async_get_unit`, uses a loopback Modbus server, and verifies
this lifecycle with two consumers on every supported HA matrix row.

### Battery RS485 bridges

`BatteryModbusTransport` takes a `unit_factory` instead of a single unit,
because it addresses several unit IDs and discovers them by scanning. The
factory must be synchronous and only acquire a handle. The transport calls it
once per unit ID for its lifetime, including IDs whose scan probe missed, and
keeps the handles across `disconnect()`/`connect()`. Only a call that raised is
retried, on the next read of that unit ID. Home Assistant
takes a hold per `async_get_unit` call until entry unload, so the host must also
memoize handles per entry, link and unit ID across transport recreation:

```python
handles: dict[int, ModbusUnit] = {}  # stored on the config entry's runtime data

def unit_for(unit_id: int) -> ModbusUnit:
    if unit_id not in handles:
        handles[unit_id] = async_get_unit(hass, entry, params, unit_id)
    return handles[unit_id]

bus = BatteryModbusTransport(host=host, unit_factory=unit_for)
```

A factory selects the `modbus_connection` backend, and `backend="pymodbus"`
with a factory raises `ValueError`. pylxpweb never closes a borrowed handle and
never falls back to an owned link. A factory that raises is treated as an
unavailable unit, not as a link fault. On a borrowed link, only link errors
count toward the reconnect gate: timeouts and connection or protocol failures.
An empty scan counts only if a probe hit a link error. Exception responses and
short replies prove that the device answered, so they never cause a recycle.
When the gate trips, the transport recycles through `unit.disconnect()`, which
drops the host's connection for every consumer; the host re-dials on the next
request. The behaviour is covered by hardware-free tests in
`tests/unit/transports/test_battery_unit_factory.py`.

These tests establish dependency and API compatibility. They do not validate
a specific physical gateway's transaction-ID behavior or firmware.
