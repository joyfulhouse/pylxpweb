# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.12.1] - 2026-12-31

Only the command line tool `pylxpweb-modbus-diag` changes, and the locked version of
`cryptography` for development. The library is the same as in 0.12.0. Tested with unit tests and
simulated devices, not on live hardware.

**If you shared files made with `pylxpweb-modbus-diag`:** versions up to 0.12.0 left serial
numbers in them, even though the files said they were sanitized. Please make new files with
this version and replace the old ones.

### Fixed

- `pylxpweb-modbus-diag` writes the registers that hold the serial numbers of the inverter
  and its batteries as `0` in the JSON, CSV, Markdown and binary files. The serial number
  was masked as text before, but could still be read from these registers. On a GridBOSS,
  input registers 115-119 are energy counters; they are `0` too. `--no-sanitize` still
  writes everything (#517, #520, thanks to @DBrotkatze).
- `pylxpweb-modbus-diag --battery-probe` writes "battery 1", "battery 2" and so on instead of
  the battery serial numbers, and masks the inverter's. It ignored the setting before.
- `pylxpweb-modbus-diag` also masks serial numbers in the suggested issue text, error messages,
  host names, warnings and the rest of the console output. It leaves out raw answers, unknown
  messages of the portal, and user names, passwords and queries in URLs. Log messages keep only
  their fixed text, numbers and the type of an error; those of other libraries are not shown.
- The CSV and Markdown files still show whether two sources differ in a masked register.

### Changed

- The replacement characters of a masked serial number are different in each run of
  `pylxpweb-modbus-diag`. Before, the original could be found by trying all serial numbers.

## [0.12.0] - 2026-12-29

Tested with unit tests, recorded register captures, and simulated devices, not on live
hardware. Hybrid runtime battery discovery is noticed on the next refresh cycle plus up
to one cloud cache interval and any portal sync delay.

### Added

- Support device type code 2060 (LXP-LB-EU 12K / FAAB-2A2B) with LXP family mapping,
  power rating decoding for HOLD_MODEL 0xA900/0x0917, and sanitized register captures
  (#512, #513, #519).

### Fixed

- Hybrid inverters now trigger a supplemental cloud battery refresh when the local transport
  surfaces a fresh battery serial not yet present in the cached cloud battery bank, allowing
  newly connected or moved batteries to appear at runtime without a restart
  (#516, eg4_web_monitor#885).
- Separate the un-prefilled **Data file** box from the URL-prefilled **Details from Home
  Assistant** box in the Device Sample issue form so drag-and-drop attachments are not
  reverted by GitHub (#515, eg4_web_monitor#886).

## [0.11.0] - 2026-12-25

**If you shared files made with `pylxpweb-collect --sanitize`:** versions up to 0.10.0 left
some serial numbers in them, and an address or account name if the portal sent one. Please
make new files with this version and replace the old ones. The details are under "Fixed".

### If you update from 0.10.0

**Calls that now raise an error**

- `get_quick_charge_status` and `get_quick_charge_detail` of an inverter with a transport
  raise `LuxpowerDeviceError` if the answer lacks register 233. They said "off" before. With
  the built-in transports it is the transport's own error, such as `TransportReadError`.
- `HTTPTransport.read_parameters` raises `TransportReadError` if the portal's answer lacks a
  requested register, and for more than 127 registers.
- Over the portal, `from_modbus_transport` refuses a GridBOSS and `MIDDevice.from_transport`
  refuses an inverter with `LuxpowerDeviceError`, as they already did locally.

**Values that change**

- `pv_string_count` of a 12kPV is 2, not 3. The `pv3_*` values are still there; the count
  tells which strings exist. It stays 3 if the power rating can't be read.
- `get_ac_charge_soc_limits` and `get_ac_charge_settings` of a `HybridInverter` take the stop
  limit of a 12000XP and 6000XP from register 161. On every model, the limit is `None` if the
  model isn't detected and the type code can't be read.
- `quickChargeMinute` is `None` if register 234 is missing, not 0.
- An impossible AC charge energy now rejects the whole energy reading of that cycle.
- The batteries of an inverter disappear if the portal reports none for 5 minutes. They
  stayed until a restart before.
- `detect_features()` keeps the model it knew if the type code (register 19) can't be read,
  and stays undetected if it knew none. It stored an unknown model before.

**Writes that now work**

- `set_ac_charge_power` on an EG4 hybrid from `from_modbus_transport` with an
  `HTTPTransport`. It raised an error before.

### Not tested on real hardware

Everything in this version was checked only with recorded and simulated data.

### Known problems

- `set_ac_charge_soc_limits`, `set_ac_charge(soc_limit=...)`, `set_ac_charge_soc_limit`, the
  property `ac_charge_soc_limit` and the portal methods in `client.api.control` use register
  67 on every model. The 12000XP and 6000XP stop AC charging at register 161. A test by an
  owner is needed before the writes can change (#474).
- In cloud mode, `write_parameters({66: raw})` (AC charge power) divides by 10 on every
  model. Off-grid models probably need the raw number (#463).
- If a wrong lifetime energy value was accepted, the correct readings after it are rejected
  for a while: at least 10 minutes if the real total is below 1000 kWh, at least 30 minutes
  if it is 0, and 3 to 5 readings otherwise. The last accepted values stay until then, on a
  GridBOSS also power and voltage.

### Added

- `cloud_fallback_available` on every device: whether it has a cloud client with
  credentials to fall back on when its local link is down. The private
  `_cloud_fallback_available` stays as an alias (#437).

### Fixed

- `pylxpweb-collect --sanitize` left some serial numbers readable: the inverter's own in
  `batteryKey`, battery serials in `batterySn`, and the master inverter's in
  `masterInverterSn` of a GridBOSS. The serials of all devices, batteries and dongles that
  the answers name are now masked in every file of the run. Locations and account fields are
  hidden too, and so are plant names in error texts. An answer that an error text quotes is
  sanitized like any other.
- With `--sanitize`, two devices whose masked serials looked the same overwrote each other's
  files. The second one now gets `_2`. File names have `x` instead of `*`, which Windows
  doesn't allow.
- `pylxpweb-collect` stopped with Ctrl+C also puts the devices it has finished into the zip
  and exits with code 130. It now writes all files at the end of the run.
- Release workflow: the last check after an upload no longer fails when PyPI publishes the
  version between its two snapshots. It takes the snapshots again, within the same limits
  as before. The check before the upload has not changed (#467).
- **`get_ac_charge_soc_limits` (`end_soc`) and `get_ac_charge_settings` (`soc_limit`) of a
  `HybridInverter` give the right stop limit for a 12000XP and 6000XP** (#474). These models
  stop AC charging at register 161. The getters read register 67, which does nothing there
  and is 0 on a 12000XP. Other models still use register 67. If `detect_features()` hasn't
  run yet, each call also reads the type code (register 19). Without a type code in the
  answer the limit is `None`. Everything else about this limit still uses register 67 on
  every model: `set_ac_charge_soc_limits`, `set_ac_charge(soc_limit=...)`,
  `set_ac_charge_soc_limit`, the property `ac_charge_soc_limit` and the portal methods in
  `client.api.control`.
- **`get_quick_charge_status` and `get_quick_charge_detail` no longer say "off" when they
  can't tell** (#474). If a local answer lacks register 233, they raise
  `LuxpowerDeviceError`. If it lacks register 234, `quickChargeMinute` is `None`, not 0.
  `remainTimeBeforeQuickChargeStop` stays 0 if the time is unknown, as documented. The
  built-in transports refuse such answers themselves.
- **`HTTPTransport.read_parameters` returns the registers that the portal sends by name**
  (#491). It dropped them, so its answer was empty or partial. `HybridTransport` had the
  same problem while its local link was down: the AC charge limits and settings were `None`,
  and the schedule getters raised `LuxpowerDeviceError`. The registers now come from the raw
  words in the portal's answer.
  - **Behaviour change:** if the answer doesn't hold every requested register, it raises
    `TransportReadError`. It does the same for more than 127 registers, instead of reading
    only the first 127.
  - `from_modbus_transport` and `MIDDevice.from_transport` now recognize the model over the
    portal too, as over a local transport. So `set_ac_charge_power` works on an EG4 hybrid
    created that way; it raised an error before. The two methods now also refuse the wrong
    kind of device (a GridBOSS or an inverter).
  - With the local link down, the quick charge status is the real one and not always "off".
  - A device that uses only the cloud client is not affected.
- **`detect_features()` no longer remembers an unknown model after a failed read.** If the
  device type code (register 19) could not be read, it stored code 0 for the rest of the
  session and could replace a model it already knew. Now it keeps what it knew, and a call
  after the next parameter refresh tries again, also for an inverter from
  `from_modbus_transport()`. The faulty values 65535 and 50 (a GridBOSS) count as not read.
  A type code that really reads 0 is still remembered.
- **The checks for wrong energy readings now include the AC charge energy**
  (`ac_charge_energy_today` and `ac_charge_energy_total`, input registers 32 and 48-49)
  (#501). A lifetime value that falls, or a value that jumps too far, rejects the whole
  reading, as for the other energy counters. EG4 Web Monitor uses this counter for the
  consumption of a 12000XP.
- **Cloud batteries no longer stay for good when the portal reports none any more** (#505),
  for example after a battery moved to another inverter. They are dropped when the portal has
  reported no battery for 5 minutes. They stay if the inverter is offline, or if the list is
  empty but a battery count is still there. An inverter without batteries is asked again
  every 10 minutes; it was never asked again before.
- **One wrong lifetime energy value no longer stops an inverter's energy values until a
  restart** (#508). After it, correct readings were rejected for good if the real total was
  below 1000 kWh. Now rejected readings are accepted when at least 5 in a row over 10 minutes
  agree with each other, so that no counter falls or jumps. If a counter that had a value
  reads 0, it takes 30 minutes. From 1000 kWh upwards the old rule stays: 3 or 5 rejections in
  a row. This applies to every lifetime counter of inverters and GridBOSS, from the portal too.
- `pv_string_count` of a 12kPV is 2, not 3. EG4's spec sheet gives it two MPPTs. The 18kPV
  has the same type code and keeps 3; the power rating in `HOLD_MODEL` tells them apart.

### Documentation

- New `docs/inverters/LUXPOWER_MODELS.md`: every inverter on Luxpower's website, with its
  number of PV inputs and the type codes and firmware codes known so far.
- New "Device Sample" issue form for owners of a model that isn't recognized yet.
- Serial numbers in three GridBOSS samples are masked, and the examples and tests no
  longer use serial numbers of real devices or a street address. Three scripts in
  `scripts/` now need `MODBUS_SERIAL` instead of falling back to one of them.

## [0.10.0] - 2026-12-23

The first stable version since 0.9.40. It contains everything from 0.10.0b1 to
0.10.0b26; the sections of those versions below have the details. Changes since
0.10.0b26 are listed at the end of this section.

### If you update from 0.9.40

**Requirements**

- Python 3.13 or newer, pymodbus 3.10.0 or newer. `yarl` is a direct dependency.
- With Home Assistant: 2026.11.0 or newer.
- For `esphome://` serial ports, install `pylxpweb[esphome]`.
- **WiFi dongle:** the first connection tries encryption. A dongle whose firmware ignores
  the attempt, instead of refusing it, can't be connected that way. If your dongle worked
  with 0.9.40 and doesn't now, set `use_ssl=False` (b7).

**Values that are now `None` or an error, where a made-up value was returned before**

- Settings that could not be read: `LuxpowerDeviceError` or `None`, not 0, "off" or a
  default (b26).
- Battery state of health that the battery doesn't report: `None`, not 100 (b5).
- State of charge and remaining capacity of the master battery on a direct RS485
  connection: `None`, unless you declare the list of batteries complete (b13).
- Daily and lifetime energy of a device with a local connection: `None` until the first
  local reading. The portal's counters no longer fill the gap (b17).
- `smart_load_power`, `grid_load_power` and `eps_load_power` with a local connection:
  `None` if the portal's value is more than 15 minutes old (new, see below).

**Values that change**

- `max_charge_current` and `max_discharge_current` in cloud mode are 10 times higher, as
  they should be (b25).
- `inverter.power_rating_kw` uses the right table for hybrid and LXP-LB models (new, see
  below).
- The old `INPUT_*` address constants for registers 6-59 were wrong and have changed.
  `INPUT_V_BAT_LIMIT` and three entries of `PARAMETER_SCALING` are gone (b25, b26).

**AC charging**

- 0.9.40 got two limits that are not in this version. `set_ac_charge_power` accepts up to
  15 kW, 0.9.40 stopped at 10 kW. `set_ac_charge_soc_limits` accepts `start_soc=0`,
  0.9.40 required at least 1. The firmware of off-grid models refuses 0.
- `set_ac_charge_power` goes through the portal if there is a cloud connection, also with a
  local one. 0.9.40 used the local connection. Without a cloud connection it works only on
  18kPV, 12kPV and FlexBOSS. On other models it raises `LuxpowerDeviceError`, because their
  register uses another unit or an unconfirmed one. That includes an 18kPV that reports
  type code 44.

**Calls that are now refused**

- Writing a setting by name to the wrong kind of device (inverter or GridBOSS) raises
  `WrongDeviceKindError` (b26).
- A redirect by the portal to another address raises an error (new, see below).

### New since 0.9.40

- **WiFi dongle:** encrypted connection for firmware V3.02, detected automatically (b7).
  This hides the traffic but doesn't prove that the other side is your dongle. All
  devices behind one dongle share one connection (b9).
- **Modbus:** a second backend, `modbus_connection`, with ESPHome serial ports and links
  shared with Home Assistant (b10, b11, b22). The default stays pymodbus.
- **Settings:** grid peak shaving with both periods (b8), GridBOSS generator charge limits
  (b15), on-grid discharge limit from 0 to 100 % (b7, b15).
- **Models:** SNA PRO-EU, GEN-LB-EU and 12000XP with type code 2102 are recognized (b13, b20).
- **For developers:** your own transports (b1), register observers (b2, b3), source and age
  of energy values and settings (b13, b16), raw register words from the portal and writes
  that are sent only once (b25), and the inverter's clock, which can only be read (b23).

### Not tested on real hardware

- **The changes since 0.10.0b26** were checked only with recorded and simulated data.
- 0.10.0b26 itself runs in EG4 Web Monitor 3.5.2-beta.11 on a system with an 18kPV and a
  FlexBOSS21 over Modbus TCP. That shows normal reading, not every change listed here.
- The wrong-device check, the errors for unread settings (b26) and the fix for late dongle
  replies (b25) were tested only with simulated devices.
- Not confirmed on a real device: on-grid discharge limits from 0 to 4 %, the value 101 for the
  AC couple end SOC, and the current limits of LXP-EU 12K and 12000XP in cloud mode.
- The encrypted dongle connection doesn't protect against someone who can change the
  traffic. See the security note under 0.10.0b7.

### Known problems

- `get_quick_charge_status` and `get_quick_charge_detail` report "off" when their register
  is missing from the answer (#474).
- `get_ac_charge_soc_limits` and `get_ac_charge_settings` return register 67 as the AC
  charge stop limit, and `set_ac_charge_soc_limits` writes it, on every model. The 12000XP
  and 6000XP stop at register 161 (#474).
- In cloud mode, `write_parameters({66: raw})` (AC charge power) divides by 10 on every
  model. Off-grid models probably need the raw number (#463).
- With an attached `HTTPTransport`, or a `HybridTransport` whose local link is down, some
  AC charge settings are `None` and the schedule getters raise `LuxpowerDeviceError` (#491).
- `pv_string_count` of a 12kPV is 3. EG4's data sheet says 2 (#494).
- **`pylxpweb-collect --sanitize` leaves some serial numbers readable:** the inverter's own
  in `batteryKey`, battery serials in `batterySn`, and the master inverter's in
  `masterInverterSn` of a GridBOSS. Check the file before you share it (#493).

### Changes since 0.10.0b26

#### Security: redirects to another address are not followed

- **Behaviour change:** the cloud client follows a redirect only within the same scheme,
  host and port. Any other redirect raises `LuxpowerAPIError`, and nothing is sent to
  the new address. If the portal has rejected the session and the client renews it, the
  same message arrives as `LuxpowerConnectionError`. If the client renews by itself after
  its own 2-hour limit, it stays `LuxpowerAPIError`.
  The error names the new address, without path, query or credentials.
  This covers every request to the portal: login, renewed login, data, settings,
  firmware, exports and the command line tools.
  - **Why:** aiohttp follows every redirect and repeats the request body on a 307 or
    308. A login's user name and password would then go to whatever address the server
    names. This is hardening: no EG4 or Luxpower portal is known to do that.
  - **Who is affected:** you, if your base URL works only because the server redirects,
    for example from `http://` to `https://` or from an old host name to a new one. If
    you trust the address in the error, use it as the base URL.
  - **Unchanged:** redirects within the same address. The portals use one to answer a
    request after the session has expired, and the client then logs in again and
    repeats the request once.
  - **Exception:** if the portal names that login page with another address, the client
    also logs in again and repeats the request once, which can be a write, but only at
    the configured address. It no longer opens the other page. Before, it gave up if
    that page could not be reached or answered with an error.
- `yarl` is now a direct dependency. aiohttp already installs it.

#### Fixed

- **With a local connection and the portal, `smart_load_power`, `grid_load_power` and
  `eps_load_power` no longer stay at their first value** (joyfulhouse/eg4_web_monitor#858).
  They exist only in the portal's answer, and that was read once. It is now read every 5
  minutes, about 12 requests per hour and inverter. Local reads don't wait for it, and an
  error in it doesn't affect them.
  - `client.close()` and `detach_local_transport()` cancel a read that is still running.
  - The off-grid models (12000XP, 6000XP) already read it with every refresh. That is
    unchanged.
- **Behaviour change:** with a local connection, `smart_load_power`, `grid_load_power` and
  `eps_load_power` are `None` if the portal's last current answer is more than 15 minutes
  old, or if there was none. If you set the runtime cache time to more than 5 minutes, the
  limit is three times that. Before, an old value was returned as if it were current.
  The time counts from the read. If you keep portal answers in the client's cache for more
  than 5 minutes, a value can be older by that cache time.
  An answer that the portal marks as old (`lost`) doesn't count. Without a local
  connection nothing changes.
- **Behaviour change:** `inverter.power_rating_kw` is right for the hybrid and LXP-LB
  models (#476). It read their rating code with the table of the off-grid models: a
  FlexBOSS21 gave 18, a FlexBOSS18 21, an 18kPV 12, a 12kPV 0 and an LXP-LB 10K 6.
  It is 0 for a GEN-LB-EU and for any LXP-LB other than the 10K, because no rating code is
  confirmed for them. An 18kPV that reports type code 44 counts as LXP-LB here.
- **`set_ac_charge_power` works again without a cloud connection** on 18kPV, 12kPV and
  FlexBOSS, as in 0.9.40. The betas raised `LuxpowerDeviceError`.

## [0.10.0b26] - 2026-12-23

**Nothing in this version was tested on a real inverter or GridBOSS.** It was checked
with recorded and simulated data for all product lines.

**In short, for Python callers:**

- A write by name of a setting that belongs to the other kind of device is refused, and
  nothing is sent. Other writes are not checked, see "Not covered" below.
- A setting that could not be read is no longer reported as 0, "off" or a default.
  Expect `LuxpowerDeviceError` or `None`.
- A local read of a GridBOSS no longer uses inverter names for its own settings.
- Without a cloud connection, a method that needs one raises `LuxpowerDeviceError`,
  not `AttributeError`.
- Three wrong entries are gone from `PARAMETER_SCALING`.

### Changed: writes to the wrong kind of device

- **Behaviour change:** `write_named_parameters` refuses a parameter that belongs only
  to the other kind of device (inverter or GridBOSS). It raises `WrongDeviceKindError`,
  a `ValueError`, before anything is sent, on local, cloud and hybrid transports.
  - **Why:** both kinds use some of the same registers for different settings, so such
    a write changed the wrong setting. `HOLD_PV_INPUT_MODE` on a GridBOSS overwrote
    the smart port modes, and `FUNC_BATTERY_BACKUP_CTRL` changed a smart load SOC
    limit. Both the local and the portal spelling of a name are refused.
  - **What to do:** if your code tries the cloud after a failed local write, it must
    not do so after this error. The name is wrong for the device on every route.
  - **Not covered:** if the kind is unknown, nothing changes. Names that the library
    does not map to a register, raw writes by address, and direct calls to
    `client.api.control` (such as `write_parameter`, `control_function` and
    `control_bit_param`) are not checked. Neither are inverter methods that write by
    address or through the cloud client. For example, `set_system_charge_soc_limit` on
    a GridBOSS still writes register 227, which is a setting of its own there.
  - On a GridBOSS, `enable_quick_charge(minute=...)` raises the same error.
    `enable_quick_charge()` without `minute`, `disable_quick_charge`,
    `set_sporadic_charge` and `write_transport_bit` raise `LuxpowerDeviceError`. None
    of them tries the cloud. `enable_battery_backup_ctrl` and
    `disable_battery_backup_ctrl` also raise it, but only without a cloud client. With
    one, they send the setting to the portal without this check, as before.
- A local write of a single bit raises `TransportReadError` if the register is
  missing from the answer it reads first. The built-in transports already refuse
  such a short answer. For other transports, the other bits would have been set to 0.

### Changed: named reads on a GridBOSS

- **Behaviour change:** on a device known to be a GridBOSS, a local
  `read_named_parameters` returns `BIT_MIDBOX_SP_MODE_1` to `_4` for register 20, not
  `HOLD_PV_INPUT_MODE`. For the other registers where a GridBOSS has a setting of its
  own (for example 227 or 233), it returns the address as the key instead of an
  inverter name.

### Changed: settings that could not be read

- **Behaviour change:** in cloud mode, 19 methods of an inverter reported "off" or 0
  when the portal's answer did not contain the setting. They now raise
  `LuxpowerDeviceError`, as they already did for an on/off setting with a local
  transport.
  - On/off: `get_charge_last`, `get_battery_charge_control`,
    `get_battery_discharge_control`, `get_ac_couple_status`,
    `get_pv_sell_to_grid_status`, `get_ac_charge_settings`
  - Methods built on these: `get_battery_charge_control_mode`,
    `get_battery_discharge_control_mode`, `get_active_charge_limit`,
    `get_active_discharge_cutoff`
  - Values: `get_charge_current_limit`, `get_discharge_current_limit`,
    `get_system_charge_soc_limit`, `get_system_charge_volt_limit`,
    `get_on_grid_cutoff_soc`, `get_off_grid_cutoff_soc`,
    `get_on_grid_cutoff_voltage`, `get_off_grid_cutoff_voltage`,
    `get_start_discharge_power`
- **Behaviour change:** six inverter methods gave a false 0, "off" or "standby",
  because they looked for the setting under a name that the answer does not use. They
  now give the same value with a local connection and with only the cloud client. With
  an attached `HTTPTransport`, or a `HybridTransport` whose local link is down, four of
  them still miss values, see "Known problems" (#491). A missing value is `None`, or
  `LuxpowerDeviceError` where only one value is returned (#474):
  - Always: `get_operating_mode`, which only said standby.
  - With a local transport: the values of `get_ac_charge_settings` and
    `get_charge_discharge_power`. The power values are `None` if the unit is not
    known for the model.
  - In cloud mode: `get_ac_charge_soc_limits`, `get_ac_charge_voltage_limits` and
    `get_sporadic_charge`.
  - In cloud mode, `get_ac_charge_settings` and `get_charge_discharge_power` returned
    their values as text, such as `'12'`. They are numbers now.
  - `get_ac_charge_voltage_limits` keeps tenths of a volt.
  - With a local transport, a failed read in `get_operating_mode` and
    `get_sporadic_charge` raises `LuxpowerDeviceError`. Before, it raised the
    transport's own error, such as `TransportReadError`.
- In cloud mode, `get_start_discharge_power` always returned 0, because the portal
  has another name for this setting. It now returns the value.
- With a local transport, the schedule getters (`get_ac_charge_schedule` and the
  other six) raise `LuxpowerDeviceError` if a time is missing from the answer.
  Before, it read as 00:00.
- **Behaviour change:** the getters of the cloud client (`client.api.control`)
  invented a value when the portal's answer did not contain the setting:

  | Getters | Before | Now |
  |---|---|---|
  | `get_battery_backup_status` and the 11 other on/off getters | `False` | raise `LuxpowerDeviceError` |
  | `get_ac_charge_type` | 0 (time) | raises `LuxpowerDeviceError` |
  | `get_battery_charge_current`, `get_battery_discharge_current` | 200 | raise `LuxpowerDeviceError` |
  | `get_system_charge_soc_limit` | 100 | raises `LuxpowerDeviceError` |
  | The seven schedule getters | 00:00 | raise `LuxpowerDeviceError` |
  | `get_ac_charge_soc_limits`, `get_ac_charge_voltage_limits` | 0 | `None` for the missing value |

  Inverter methods that ask the cloud client pass this on.
- **Behaviour change:** these cached inverter properties returned 0 when the
  parameters were loaded but did not contain the setting. They now return `None`, as
  they do before the first load: `ac_charge_power_limit`, `pv_charge_power_limit`,
  `battery_charge_current_limit`, `battery_discharge_current_limit`,
  `discharge_recovery_lag_soc`, `discharge_recovery_lag_volt` and
  `quick_charge_minute`.
- `battery_soc_limits` reported 10 % for a missing limit. That entry is now `None`.

### Changed: devices without a cloud connection

- **Behaviour change:** on a device with only a local connection, methods that need the
  portal raised `AttributeError: 'NoneType' object has no attribute 'api'`. They now
  raise `LuxpowerDeviceError` with the reason.
  - **Inverter and GridBOSS:** the inverter setters that go only through the portal,
    quick discharge, all GridBOSS settings and firmware updates.
  - **Inverter without any connection:** also quick charge, `read_parameters`,
    `write_parameters` and the methods built on them, such as
    `get_ac_charge_soc_limits`.
  - **Station from `Station.from_local_discovery`:** `set_daylight_saving_time`,
    `get_daylight_saving_time_enabled` and `ParallelGroup.get_combined_energy`.
- `is_local_only` raised the same `AttributeError` for such a device. It now returns
  `True`.

### Removed

- Three wrong entries in `PARAMETER_SCALING`. They contradicted the register
  definitions in `pylxpweb.registers`, and the library never read them. An SNA
  PRO-EU dump with raw and portal values side by side (eg4_web_monitor#760)
  confirms the definitions:

  | Parameter | Register | Entry said | Raw | Portal | Definition |
  |---|---:|---|---:|---|---|
  | `HOLD_LEAD_ACID_DISCHARGE_CUT_OFF_VOLT` | 100 | ÷100 | 420 | 42 V | ÷10 |
  | `HOLD_EQUALIZATION_VOLTAGE` | 149 | ÷100 | 588 | 58.8 V | ÷10 |
  | `HOLD_AC_CHARGE_BATTERY_CURRENT` | 168 | ÷10 | 30 | 30 A | whole amps |

  `PARAMETER_SCALING[name]` now raises `KeyError` for these names. Use
  `HOLDING_BY_API_KEY[name].scale` from `pylxpweb.registers`.

### Added

- `pylxpweb.device_kind`: whether a device is an inverter or a GridBOSS, as read
  from holding register 19, locally or through the portal. Transports report it
  as `device_kind`. It is `UNKNOWN` until the register was read, for type codes the
  library does not know (including 0), and while two readings contradict each other.
- `WrongDeviceKindError`, for the refused writes described above.

### Known problems

- `get_quick_charge_status` and `get_quick_charge_detail` still report "off" when their
  register is missing from the answer (#474).
- `get_ac_charge_soc_limits` and `get_ac_charge_settings` return register 67 as the AC
  charge stop limit. Off-grid models (12000XP, 6000XP) stop at register 161 instead
  (#474). `set_ac_charge_soc_limits` writes register 67 on every model.
- In cloud mode, `write_parameters({66: raw})` (AC charge power) divides the value by 10
  for every model. Off-grid models probably need the raw number, so a tenth of the
  wanted value would be sent (#463).
- With an attached `HTTPTransport`, or a `HybridTransport` whose local link is down,
  the values of `get_ac_charge_soc_limits`, `get_ac_charge_voltage_limits` and
  `get_charge_discharge_power`, and the power and stop limit of
  `get_ac_charge_settings`, are `None`. The seven schedule getters raise
  `LuxpowerDeviceError`. That transport drops the values that the portal returns by
  name. Before, these getters reported 0 or 00:00 (#491).

## [0.10.0b25] - 2026-12-21

### Changed

- **Breaking for code that imports them:** the legacy `INPUT_*` address
  constants for input registers 6-59 were displaced (for example `INPUT_P_PV1`
  was `(6, 7)`; PV1 power is register 7). They now match the typed table in
  `pylxpweb.registers`. The library itself never read them. 36 constants change
  value, and 24 of those change between an `int` and a pair. The scale comments
  for registers 4, 81, 82 and 98 now say ÷10, and the one for holding register
  103 says 100 W steps instead of percent.
- **Breaking:** `INPUT_V_BAT_LIMIT` is removed. It pointed at the high word of
  a lifetime energy counter, and no register in that block holds a battery
  voltage limit.
- **Behaviour change for Python callers:** in cloud mode, `max_charge_current`
  and `max_discharge_current` were 10 times too low. The portal sends
  `maxChgCurr` and `maxDischgCurr` in 0.1 A steps, not 0.01 A:

  | Portal sends | Before | Now |
  |---:|---:|---:|
  | 6000 | 60 A | 600 A |
  | 5000 | 50 A | 500 A |
  | 2500 | 25 A | 250 A |

  `scale_runtime_value()` and the exported `INVERTER_RUNTIME_SCALING` table
  change the same way. They now leave `maxChgCurrValue` and
  `maxDischgCurrValue` unscaled, because those are already in amps. Local mode
  was already right, and no Home Assistant entity shows these two properties.
  Only EG4 hybrids were compared with a local reading, and their discharge
  limit had a single value (600 A). For the LXP-EU 12K and 12000XP the change
  rests on portal captures alone.
- Development dependency locks were refreshed (#455). The declared runtime
  requirements are unchanged.

### Added

- `ParameterReadResponse.raw_registers` decodes a portal parameter read's
  `valueFrame` into the register words the inverter returned. The named
  parameters are the portal's own decoding and can hide bits it does not know.
- `control.read_parameters(..., use_cache=False)` asks the portal again instead
  of returning a response this client has cached, and raises `LuxpowerAPIError`
  if the reply names another inverter or register range. The cached copy of
  that read is dropped, and the new reply is not cached.
- `control.write_parameter(..., single_attempt=True)` sends at most one write
  POST to the portal (a login may precede it). By default a write is repeated
  after a transient error such as `DATAFRAME_TIMEOUT`, although it is unknown
  whether the inverter applied the first one. That default is unchanged
  (eg4_web_monitor#799). With the option, middleware of an injected aiohttp
  session is bypassed, and a redirect or a session the portal rejects is raised
  as an error.

### Deprecated

- `schedule1_enabled` and `schedule2_enabled` in the result of
  `get_ac_charge_settings()`. They do not say whether a schedule is on. With a
  local transport they are always `False`. In cloud mode each one is
  `bool(value)` of the portal's `HOLD_AC_CHARGE_ENABLE_1` or `_2`, or `False`
  if that key is missing; even the string `"0"` gives `True`. The registers
  behind those keys, 72 and 73, hold the start and end time of AC charge window
  3. The returned values are unchanged for now.

### Fixed

- The GridBOSS definitions for smart port 1 current (input registers 18 and 19)
  now name their cloud fields, `smartLoad1L1RmsCurr` and `smartLoad1L2RmsCurr`,
  so `BY_CLOUD_FIELD` gains those two keys. The cloud path already read both,
  so no reported value changes. Ports 2-4 stay without one until a live read
  ties them.
- The definitions for holding registers 68-73 (AC charge schedule) no longer
  bound each word as a separate hour, minute or enable flag. Each one is a
  packed time (hour in the low byte, minute in the high byte), so the old
  limits excluded values such as 14:30. The descriptions now name the window
  and edge. `min_value` and `max_value` are now `None`, so check for that
  before comparing with them. Names and parameter keys are unchanged, and
  nothing in the library enforced the old limits.
- WiFi dongle: a frame that isn't the answer to our request no longer leaves
  later replies one request behind. The request used to be resent on the same
  connection while the first was still unanswered, so a later read of the same
  register could return the old value, or appear to confirm a write. Now such
  frames are skipped and the request is not resent. If a mismatched or damaged
  frame arrives, we wait up to 3 s more for our reply; if it doesn't come, the
  connection is replaced, and a read is resent at most once. `write_parameters`
  still sends each write frame once, and `write_named_parameters` still repeats
  its sequence as before. A request that was cancelled, or a write acknowledged
  with another value, also gets a new connection before the next request.
  Reproduced offline only. A stray reply with the same serial, function and
  register still can't be told apart
  ([#464](https://github.com/joyfulhouse/pylxpweb/issues/464)).

## [0.10.0b24] - 2026-12-21

### Fixed

- A failed or short `bms_data` read (input registers 80-112) in the combined
  local read no longer blanks the runtime's BMS-derived fields for that poll
  (#441). `battery_current`, `temperature_t1`..`t5`, the BMS limits and cell
  data, and the BMS part of `fault_code` / `warning_code` now keep the values
  from the last accepted runtime (one that passed validation, from either
  read path) instead of going to None/0. The status codes are re-merged with
  the current inverter code, so a cleared inverter fault never comes back.
  With no earlier runtime the fields stay None. `InverterRuntimeData` gains
  `bms_data_missing` and `with_bms_fields_from()`.

- A cloud request that races `LuxpowerClient.close()` (for example a Home
  Assistant config-entry reload while a refresh is in flight) now raises the
  new `LuxpowerSessionClosedError`, a `LuxpowerConnectionError` subclass. It
  used to fail inside aiohttp with
  `'NoneType' object has no attribute '_timeout_ceil_threshold'`, get logged
  as "API request error #1" and arm the request backoff. Session closure is
  no longer counted as a request error or retried by the login loop. A
  request on an injected session the caller has already closed raises the
  same error, and the client never replaces a session it does not own. Once
  the session is closed, no reply (a 401, an HTML login page, a transient or
  `apiBlocked` reply, an HTTP error, or a reply that was already buffered)
  triggers re-authentication, a retry or backoff, and a pending backoff is
  not slept first. Login no longer reports success when the session closes
  while it is in progress, and the direct-session export and locale lookups
  raise the same error (#442, reported by @ivanfmartinez).

### Changed

- The release build uses the hermetic `uv_build` 0.14.0 backend so the source
  distribution meets PyPI's PAX tar rules (#438). Development dependency
  locks were refreshed (#443-#445).

## [0.10.0b23] - 2026-12-18

### Added

- New `pylxpweb.clock` package for the inverter clock in holding registers
  12-14 (observe only, eg4_web_monitor#728). It decodes and encodes the
  register words, classifies a reading against a time zone (in sync, stale
  DST, doubled, unknown) and runs a pure DST-and-drift policy. Every write
  the policy proposes is checked by dry-run pre-send guards. The packing is
  inferred from captured dumps; nothing proves write semantics yet.
  `ClockDisciplineManager` reports would-write events but runs only in observe
  mode. `CLOCK_WRITE_SCOPE` is empty, and `TransportClockPort.write_words()`
  always raises `ClockWriteNotPermitted`. Registers 12-14 are still absent
  from the named-parameter write map.

- `BaseInverter.read_clock()` reads the clock with one fresh local register
  read and records its round trip. It never uses the parameter cache. Hybrid
  transports read through their local side only, and the cloud API is
  refused.

- Transports gain a public `exclusive()` async context manager that holds the
  transport's task-reentrant operation lock across several calls: the
  Modbus operation guard, the shared dongle channel lock, or the local side
  of a hybrid transport. The new runtime-checkable `ExclusiveTransport`
  protocol names this capability. `InverterTransport` is unchanged, so
  third-party transports without `exclusive()` still pass device attachment.

## [0.10.0b22] - 2026-12-18

### Added

- Modbus TCP and serial transports expose read-only timing counters through
  `timing_snapshot()` and `reset_timing()`. The `TransportTiming` snapshot
  covers operation-lock wait and hold time, per-frame round trip, and failed
  frames. A host can use it to tell queueing inside pylxpweb from gateway
  turnaround when it schedules a shared endpoint. The counters are
  diagnostic only and do not change scheduling (#350).

- `EG4MasterProtocol.reconstruct_with_slaves()` returns the decoded master
  together with a `MasterReconstruction` outcome. The outcome explains why the
  master's own SOC and remaining capacity were recovered or withheld, for
  example `"not_attested"`, `"full_capacity_mismatch"` or
  `"no_unique_remaining"`. After each `read_all()`,
  `BatteryModbusTransport.master_reconstruction` and
  `master_reconstruction_missing_units` record the latest outcome, with
  `"units_missing"` and `"no_master"` added at the bus level. The outcome is
  diagnostic only, and `decode_with_slaves()` results are unchanged. See the
  consumer contract in `docs/BATTERY_RS485_PROTOCOLS.md` (#384).

- `BatteryModbusTransport(unit_factory=...)` runs battery reads on a
  host-owned Modbus link, such as Home Assistant's `async_get_unit`. The
  factory is called once per unit ID for the transport's lifetime; only a
  call that raised is retried. Borrowed handles are never closed and there is
  no owned-link fallback. On a borrowed link, only link errors can trigger a
  recycle (`unit.disconnect()`); exception responses, short replies and
  refused acquisitions cannot, and a tripped gate recycles the link once.
  After `disconnect()` the transport refuses reads and skips scans without
  touching the host's link. Owned links keep their existing error accounting.
  `backend="pymodbus"` with a factory is rejected (#363).

### Changed

- The `modbus-connection` extra now requires `tmodbus>=1.1.0` and
  `modbus-connection[tmodbus]>=4.12.7` (previously 0.6.2 and 4.10.0). Home
  Assistant 2026.11.0 pins these versions. tmodbus 1.1.0 waits for the
  link's release in `close()`, so pylxpweb no longer needs its owned-link
  release gate (#345).
- Requests on an owned modbus-connection link now run to completion even if
  their caller is cancelled, and the next request and the owned close wait
  for them. This stops a caller cancelled during modbus-connection's own
  desync drop from letting a replacement serial or ESPHome link open before
  the old one is released. A `check_link()` timeout could trigger this, and
  the removed gate used to cover it. Host-shared units are unaffected.

### Removed

- The private `ReleaseGatedModbusConnection` wrapper, its
  `_connect_client` override and its reads of tmodbus/serialx internals.
  Owned links now use the plain `ModbusConnection`. The bounded close wait
  stays: a close that has not finished within `LINK_RELEASE_TIMEOUT_SECONDS`
  still blocks a replacement dial on that transport.

### Fixed

- A request on an owned Modbus connection no longer waits without bound for
  an earlier request whose caller was cancelled while it dropped a
  desynchronised link. The wait is bounded, from the first wait, by one dial
  and one response at the transport's `timeout` plus
  `LINK_RELEASE_TIMEOUT_SECONDS`, so an ordinary request abandoned on a slow
  peer never fails the next one. Past the bound the request raises a read
  error without dialing, and later requests fail at once until the abandoned
  request finishes. A recycle in that state is skipped rather than racing the
  release.
- `BatteryModbusTransport.read_all()` clears `master_reconstruction` and
  `master_reconstruction_missing_units` when it starts, so a poll that raises
  no longer leaves the previous poll's outcome behind (#384).
- `BusMasterReconstruction` is exported from `pylxpweb.transports`. The docs
  now say that `master_reconstruction_missing_units` is filled for every
  outcome once a master answers, that a missing unit is any unit without
  decodable data, and how to list the PEP 695 aliases' members.
- The transport timing docs list the counters' known gaps: uncounted
  `connect()`/`disconnect()` lock holds, unrecorded cancelled frames, and
  settler waits or lazy re-dials inside `frame_round_trip` (#350).

## [0.10.0b21] - 2026-12-18

### Fixed

- `set_inverter_ac_couple_end_soc` accepts 101 as well as 0-100 and the 255
  sentinel. The Luxpower portal's End SOC help text documents 101 as keeping
  the AC couple bypass on after the battery is full
  (joyfulhouse/eg4_web_monitor#768). Whether the cloud stores 101 and the
  firmware honours it is unverified. Start SOC stays 0-100.

## [0.10.0b20] - 2026-12-15

### Fixed

- Read single-phase EPS voltage on SNA PRO-EU units reporting device type
  0x4006. The three CHAA-0606 samples from joyfulhouse/eg4_web_monitor#760
  now retain the 230.1 V reading. Unrelated input words previously caused
  valid frames to be rejected as implausible split-phase voltages.
- Identify the observed rating 7 as SNA PRO-EU 6.5K without assigning an XP
  register map, write capability or power ceiling.

## [0.10.0b19] - 2026-12-15

### Fixed

- The firmware runner reports a parallel backup warning immediately (#424).
  It stops before starting the affected component. After operator confirmation
  and backup preparation, callers can pass the returned `parallel_warning`
  as `parallel_acknowledgement` for that device and offer. Other denials
  remain in force. The library leaves EPS control to the caller.

## [0.10.0b18] - 2026-12-14

### Fixed

- GridBOSS with a local transport: a rejected cloud fallback no longer
  replaces the accepted Smart Port modes or advances the refresh timestamp.
  In 0.10.0b17 this could make a rejected reading look authoritative to a
  consumer performing entity cleanup. Voltage measurements can still be
  shown during an outage without promoting the rejected configuration.
  Use this preview in place of 0.10.0b17 for hybrid GridBOSS installations.

## [0.10.0b17] - 2026-12-14

### Changed

- CI uses astral-sh/setup-uv 10.4.2 (#413, Dependabot).

### Fixed

- Decode HOLD_MODEL rating 6 on device type 38 as a 6 kW 6000XP, not a
  12 kW unit. Expose the detected off-grid rating after local discovery without
  adding partial ratings to the system-level validation inputs
  (joyfulhouse/eg4_web_monitor#740).
- Keep local and HTTP energy validation histories separate across outages
  (#396). While configured for local readings, inverter and MID daily and
  lifetime counters and their provenance are unavailable without an accepted
  local sample. Cloud runtime fallback continues, but a delayed cloud sample
  cannot establish a daily reset. The selected device stream remains the
  authority for its own resets, including the first local read after midnight.
  Replacing a dedicated HTTP connection with a local transport also clears
  its cached cloud counters immediately, even if the first local read fails.
  Cloud-only devices and the separate parallel-group endpoint retain their
  existing source policy. This does not repair previously recorded statistics.

## [0.10.0b16] - 2026-12-09

### Added

- `BaseInverter.parameter_freshness`: per-setting freshness and provenance for
  the parameter cache (joyfulhouse/eg4_web_monitor#724). Each installed
  parameter read gets a monotonic generation and a `ParameterReadResult`
  (source `"local"`/`"cloud"`, completeness, registers refreshed, keys
  returned, write-during-read flag). Each key gets the source, generation and
  holding register of the read that last returned it. A register re-read by a
  newer read supersedes older keys for it in either naming, so a carried
  alias left by a partial read (#282 carry-forward) or a cloud-fallback refill
  can be told apart from the fresh value (`is_current`,
  `current_keys_for_register`). `parameter_register` /
  `parameter_keys_for_register` map names to registers per source, including
  the AC Charge registers 68-71 whose local names are cloud window-2 fields.
  `parameters` keeps its shape and contents. The snapshot is withheld (None)
  once `parameters` is replaced or any key or value is changed outside the
  library's fetch.

### Fixed

- Raise `LuxpowerAPIBlockedError` (a `LuxpowerAPIError` subclass, so existing
  handlers keep working) when the portal refuses a request with `apiBlocked`,
  and record it as a request error so the client backs off before its next
  request. Previously the refusal left the backoff untouched, letting a polling
  caller replay it at full rate (joyfulhouse/eg4_web_monitor#734).
- Bound the client's exponential backoff calculation so a long run of request
  errors (about 1,025 consecutive) no longer raises `OverflowError` outside the
  `LuxpowerError` hierarchy; the delay stays capped at its maximum.

## [0.10.0b15] - 2026-11-11

### Added

- Add bounded cloud setters for GridBOSS generator charge thresholds and remote
  auto turn-off time (#705). Local GridBOSS register decoding is deferred until
  controlled portal changes can be paired with local dongle raw reads.

### Fixed

- Allow on-grid discharge cut-off SOC writes from 0-100% instead of 10-100%
  (joyfulhouse/eg4_web_monitor#713); device/portal acceptance still applies.

- Parallel group `first_device_serial` is now the group's primary inverter.
  Cloud role labels "Primary"/"Master" are recognized and GridBOSS rows are
  never chosen when the group has inverter rows, so groups listing the
  GridBOSS first no longer report its serial (joyfulhouse/eg4_web_monitor#706).

## [0.10.0b14] - 2026-10-25

### Fixed

- Clamp the link-probe backoff exponent so sustained outages cannot overflow
  and prevent inverter or GridBOSS recovery (#389, #390). Thanks to
  @notexpected for the fix. Recovery regressions cover deep failure counters
  and verify that successful probes reset the backoff state (#391).

### Changed

- Future Home Assistant compatibility support starts at 2026.10.0; CI covers
  that minimum and current stable 2026.10.4. Older HA environments are no
  longer tested. Standalone Python 3.13 library support is unchanged.

## [0.10.0b13] - 2026-10-20

### Added

- Energy provenance preserves source identity and aware UTC acquisition time
  across HTTP caches, local reads, validation, and component aggregates (#383).
  Device measurement times and counter days remain explicitly unknown without
  supporting evidence; HTTP receive time does not establish a daily reset.

### Changed

- Master battery SOC and remaining capacity are now nullable throughout public
  battery models and properties (#384). Reconstruction requires explicit
  `topology_complete=True` and a complete physical inventory; discovery and
  selective polling leave these measurements unknown. Ambiguous uint16 capacity
  wraps are rejected, while valid empty packs retain zero.

- Split `pylxpweb[esphome]` from `pylxpweb[modbus-connection]`: TCP and serial
  installs no longer pull aioesphomeapi. ESPHome users must select the new
  extra, which includes the optional Modbus backend.
- CI now co-installs actual Home Assistant 2026.8/9/10 releases on Python 3.14
  with their Modbus manifest requirements, ESPHome API pin, and package
  constraints. A real HA `async_get_unit` lifecycle test covers host ownership.
  See `docs/HOME_ASSISTANT_COMPATIBILITY.md` for verified dependency floors.

### Fixed

- Rejected GridBOSS HTTP samples no longer replace the fallback data behind
  accepted energy values and their provenance.

- Recognize field-reported GEN-LB-EU device code 20 and 12000XP code 2102
  without masking high bits; preserve raw codes through discovery and scanning.

- Battery auto-discovery now caches responding unit IDs instead of probing every
  possible ID on every poll (#364). Call `scan_units()` to discover added batteries;
  initial empty scans retry, and later empty scans preserve known polling IDs.

## [0.10.0b12] - 2026-10-04

### Fixed

- A single dongle response timeout is logged at debug level while
  `TransportTimeoutError` continues to report the failed request to its caller.

## [0.10.0b11] - 2026-10-04

### Changed

- **Battery Modbus owned-link backend port** (#348): `BatteryModbusTransport`
  supports `backend="modbus_connection"` through per-unit register adapters on
  one connection, while `auto` retains pymodbus. Injection is tracked in #363.

- **pymodbus floor raised to `>=3.10.0`** (#342). The Modbus client seam calls
  `read_*(..., device_id=...)`, a keyword pymodbus introduced in 3.10.0 (3.9.x and
  earlier name it `slave=`), so the previous `>=3.6.0` floor admitted versions that
  fail at call time.

### Fixed

- `TransportConfig.from_dict()` now loads an explicit `"backend": null` as
  `backend="auto"`, the same as a missing key, instead of raising (#343).

- Release-workflow Docker build tests now skip (instead of failing) when the
  Docker CLI is missing or its daemon is unreachable on a developer machine;
  whenever `CI` or `GITHUB_ACTIONS` is set to any value (even `false` or empty,
  matching the suite's existing `is_ci_environment()` check) an unusable Docker
  still fails them so the release build gate cannot be skipped silently (#356).

### CI

- The "Modbus transports on Home Assistant pins" job now also runs with
  `serialx[esphome]==1.9.0`, the version Home Assistant 2026.9.0 pins, next to
  the existing 1.10.0 and 1.8.2 rows (#353).

## [0.10.0b10] - 2026-10-03

### Added

- **Backend-neutral Modbus client seam** (`pylxpweb.transports._modbus_client`).
  `ModbusTransport` and `ModbusSerialTransport` now do wire I/O through a
  `RegisterClient` adapter shaped like Home Assistant's `ModbusUnit` protocol
  instead of calling pymodbus directly. Two backends ship:
  - `backend="pymodbus"` — the historical default, unchanged behaviour,
    still carrying the gateway transaction-ID workaround.
  - `backend="modbus_connection"` — Home Assistant's shared-connection
    library (`modbus-connection[tmodbus]`, tmodbus + serialx). Opt-in via
    the new `modbus-connection` extra: `uv add 'pylxpweb[modbus-connection]'`.
  - `backend="auto"` (the default) keeps pymodbus except for serial ports
    only serialx can open (`esphome://…`) or an injected `unit=`, which select
    `modbus_connection`.
- **Host-shared Modbus links**: both transports accept `unit=` — a
  `ModbusUnit`-shaped object such as the one Home Assistant 2026.9's
  `homeassistant.components.modbus.async_get_unit()` returns. The transport
  then performs no dialing, never closes the shared link, and heals a wedged
  link through the unit's own `disconnect()` (that library's documented
  recovery path) instead of a close-and-redial.
- `TransportConfig.backend` (serialised as `"backend"`, default `"auto"`),
  passed through by `create_transport_from_config()`.
- Home Assistant / ESPHome serial-proxy support via `esphome://` ports on the
  `modbus_connection` backend
  ([#180](https://github.com/joyfulhouse/pylxpweb/issues/180)); the extra
  pulls in `serialx[esphome]` (aioesphomeapi), which serialx needs to register
  that scheme. pymodbus remains pyserial-based upstream, so this no longer
  waits on it.
- CI job running the Modbus transport tests against Home Assistant's pins
  (pymodbus 3.13.1, modbus-connection 4.10.0, tmodbus 0.6.2) with serialx
  1.10.0 (HA 2026.9.1–2026.9.4) and 1.8.2 (HA 2026.8.x, the extra's floor),
  plus extra resolution checks under HA 2026.8.0, 2026.9.0 and 2026.9.4
  constraints.

### Changed

- Typed transport errors raised from a backend failure keep the *backend's*
  exception as `__cause__` (for example pymodbus' `ConnectionException`), not
  the seam wrapper, preserving the existing contract for callers that inspect
  the chain. Errors synthesized from pymodbus response objects retain their
  historical message and no explicit cause.
- `ModbusTransport.async_shutdown()` and both transports' `disconnect()` await
  owned closes. A close stays tracked until it completes, so a cancelled waiter
  does not lose it and every later `disconnect()`/`async_shutdown()` awaits the
  same close. `connect()` (including the replacement dial after a failed or
  cancelled one) waits for every prior owned close before dialing, and serial
  `connect()` now takes the operation lock, as TCP's does. Serial `disconnect()`
  is that transport's only shutdown, so like TCP's `async_shutdown()` it does
  not wait for the operation lock: it closes the port at once, and an
  in-flight operation raises `TransportConnectionError`, as before.
- On `modbus_connection`, an owned connection never dials a new link while
  one it created earlier is still held. tmodbus 0.6.2 returns from `close()`
  before serialx has closed the port's descriptor (or ESPHome connection). So
  the owned connection records every link's serialx `wait_closed()` when the
  link is created. Before every dial it waits for all earlier links to be
  released: after pylxpweb's own disconnect, and after modbus-connection's
  automatic reconnect following a desync. The wait is bounded at 5 s and
  never cancels; a link still held at that bound fails the dial as a
  connection error.
  `disconnect()`/`async_shutdown()` spend one 5 s budget on the close
  (including an in-flight connect) and those releases. If the budget runs out
  they log a warning and return (releasing the operation lock where they hold
  it). The transport keeps tracking the link, and the next `connect()` raises
  `TransportConnectionError` while it is still held. That budget is spent
  once per held link across teardown and modbus-connection's automatic
  redials together. Later attempts only check whether the link has been
  released, so a link that stays held fails each redial at once instead of
  stalling every operation by the bound again. Owned serial connections warn
  when redials are not gated: once per process if the private hook is missing, and once
  per connection if the tmodbus layout hides a link's release. A
  replacement on another
  transport instance may still collide with a link that outlives the bound.
  asyncio TCP sockets expose no such wait. With an empty write buffer they are
  closed by the time a close waiter resumes; unsent data would delay that
  unobservably. A close that raises is dropped from tracking instead of
  re-raising on every later `disconnect()`/`connect()`.
- On a host-shared link (TCP and serial), the error-recycle gate counts only
  link errors (timeouts, connection/protocol failures); a device's exception
  response never recycles an endpoint other units and host consumers are
  using. Owned links keep the historical total-error gate.
- A peer that accepts requests and never replies raises `TransportReadError`
  on reads and `TransportWriteError` on writes with either backend: the
  `modbus_connection` response timeout is mapped to the classes the default
  pymodbus path has always raised there (`TransportTimeoutError` is not a
  subclass of `TransportReadError`). pymodbus's mapping is unchanged.
- The `modbus-connection` extra requires modbus-connection[tmodbus] >=4.10.0
  and tmodbus >=0.6.2 (Home Assistant 2026.9's pins) and serialx[esphome]
  >=1.8.2: Home Assistant installs integration requirements under its
  `package_constraints.txt`, which pins serialx 1.8.2 on 2026.8.x, 1.9.0 on
  2026.9.0 and 1.10.0 on 2026.9.1–2026.9.4, so a higher floor would fail to
  install there. Every serialx from 1.8.2 ships the `esphome://` platform.
  The CI constraint check covers HA's `package_constraints.txt` only.
  aioesphomeapi is pinned by HA's `esphome` integration manifest instead
  (45.6.1 on 2026.8.0, 46.2.0 on 2026.9.x). Each HA-pinned serialx accepts
  that release: 1.8.2 needs aioesphomeapi >=44.17.0, and 1.9.0/1.10.0 need
  >=46.0.0. `uv.lock` tests the
  latest stable graph (modbus-connection 4.12.3, tmodbus 0.6.2, serialx 1.11.0,
  aioesphomeapi 46.6.0); the backend's tests run from the default dev
  dependency group, so `uv run pytest` works without extras.
- The optional TCP backend requires correctly echoed transaction IDs; gateway
  hardware/firmware compatibility needs a packet capture. Owned TCP or
  pyserial-supported serial transports can roll back by persisting `pymodbus`
  (or `auto`) and recreating the transport. Injected units require removing the
  injection and coordinating host ownership; `esphome://` needs another port or
  bridge for pymodbus, so neither can roll back by toggle alone.

## [0.10.0b9] - 2026-09-04

### Changed

- **One serialized TCP socket per physical dongle** (closes
  [#329](https://github.com/joyfulhouse/pylxpweb/issues/329)): every
  `DongleTransport` in a process that targets the same dongle
  (`host:port` + `dongle_serial`, host normalized by strip + lowercase only)
  now shares an endpoint-scoped `DongleChannel` — default-on for every
  construction path (factories, `Station.attach_local_transports`, CLI,
  direct constructor). A live probe showed a dongle *accepts* a second TCP
  client but cannot sustain two (38 evictions and 5 cross-routed replies in
  12 min for the later client, 2× poll-gap for the first), so per-device
  sockets are no longer opened. The channel owns the streams, the connect /
  transaction / operation locks, the TLS-PSK detection memo, the single
  `connected` flag, a monotonic `generation` (a transaction spanning a
  reconnect fails coherently instead of parsing a stale stream) and the
  lease set: `connect()` takes an idempotent lease, `disconnect()` /
  `async_shutdown()` release it, and the last release closes the socket
  (bounded) and retires the channel. `async_shutdown()` stays bounded and
  tears the shared stream down in exactly three cases: the shutting-down
  transport owns the active dial; it owns the in-flight transaction; or it
  held the last lease with nothing in flight — the latter two under the
  connect lock and only when that lock is provably free (nobody holds it,
  nobody is queued for it). Otherwise it releases its lease and returns at
  once, never blocking behind another lock taker. Multi-step operations are
  serialized per
  channel, so two devices on one dongle can no longer interleave steps.
  New keyword-only `DongleTransport(..., shared_channel=False)` keeps the
  previous private-socket behaviour. Attaching to an endpoint with a
  different `use_ssl` mode or a different `dongle_serial` on the same
  `host:port` raises the new `DongleChannelMismatchError`; attaching from a
  different running event loop raises `DongleChannelLoopError` (both are
  `TransportConnectionError` subclasses, exported from `pylxpweb.transports`).
  Per-operation knobs (timeouts, block size, write retries, family) remain
  per-transport. `DongleTransport.is_connected` now means "this transport
  holds a lease on a live socket": a sibling's open socket no longer reports
  an un-leased transport as connected, and a transport that uses the shared
  socket without calling `connect()` takes its lease on first use.
  `check_link()` now runs under the channel operation lock like every other
  wire-touching operation, so a link probe can never interleave with a
  sibling device's multi-step read; its single budget covers waiting for that
  lock too, and a probe that stays queued for the whole budget returns
  `False` without touching the socket.

## [0.10.0b8] - 2026-09-02

### Added

- **Complete Grid Peak Shaving library surface** (companion to
  [joyfulhouse/eg4_web_monitor#592](https://github.com/joyfulhouse/eg4_web_monitor/issues/592)):
  - New register constants `HOLD_GRID_PEAK_SHAVING_SOC` (207),
    `HOLD_GRID_PEAK_SHAVING_VOLT` (208), `HOLD_GRID_PEAK_SHAVING_SOC_2` (218),
    and `HOLD_GRID_PEAK_SHAVING_VOLT_2` (219), exported from
    `pylxpweb.constants` alongside the existing power constants.
  - New `BaseInverter` setters/properties, mirroring
    `set_grid_peak_shaving_power` / `grid_peak_shaving_power_limit` with the
    same transport-first-then-cloud-named routing:
    `set_grid_peak_shaving_power_2` / `grid_peak_shaving_power_2_limit`
    (register 232, deci-kW, 0.0-25.5 kW),
    `set_grid_peak_shaving_soc` / `grid_peak_shaving_soc` and
    `set_grid_peak_shaving_soc_2` / `grid_peak_shaving_soc_2`
    (registers 207/218, raw 1:1 percent, 0-100), and
    `set_grid_peak_shaving_volt` / `grid_peak_shaving_volt` and
    `set_grid_peak_shaving_volt_2` / `grid_peak_shaving_volt_2`
    (registers 208/219, raw decivolts, cloud volts; the 40.0-64.0 V range
    check is a maintainer-chosen guard — the firmware/portal bound is
    unknown).
  - The five existing holding-register rows (207/208/218/219/232) now carry
    `ha_entity_key` values, and the two voltage rows carry the
    maintainer-chosen 40.0-64.0 V guard range.
  - Feature detection now treats the presence of
    `_12K_HOLD_GRID_PEAK_SHAVING_POWER_2` alone as `grid_peak_shaving`
    support (any-of with the PS1 register), so a device exposing only the
    time-period-2 register is not mis-detected; `has_pv_series_registers`
    remains keyed on the PS1 register only.

## [0.10.0b7] - 2026-09-02

_0.10.0b6 was tagged but never published (the release workflow rejected a squash-merged release commit); this is the same content._

### Added

- **TLS-PSK support for the WiFi dongle transport, with automatic detection
  and plaintext fallback** (extends PR
  [#314](https://github.com/joyfulhouse/pylxpweb/pull/314) by
  [@dpw13](https://github.com/dpw13), who authored the underlying TLS-PSK
  implementation): dongle firmware V3.02 encrypts port 8000 with TLS-PSK.
  `DongleTransport(use_ssl=...)` is now tri-state — `True` forces TLS (a
  handshake rejection fails fast as `TransportConnectionError` instead of
  burning the retry ladder on a doomed handshake), `False` forces
  plaintext (pre-#314 behavior, never probes), and `None` (the new
  default) auto-detects: the first connection attempt probes TLS, and
  ONLY a definitive `ssl.SSLError` handshake rejection is treated as "no
  TLS support" — the same attempt falls back to plaintext and the
  negative verdict is cached per-instance for 24 hours, re-probed after
  the TTL expires (this re-probe is also the upgrade pin: a
  plaintext-only dongle whose firmware is later upgraded to add TLS is
  picked up on the next re-probe). Any other TLS-probe failure —
  timeout, connection abort, connection reset, or any other `OSError` —
  is fully inconclusive: it stays on the ordinary retry/backoff ladder
  with NO cached verdict and NO plaintext fallback, so an active
  on-path attacker cannot force a downgrade by disrupting the
  handshake. This deliberately means firmware that silently discards
  the TLS ClientHello (rather than cleanly rejecting it) cannot be
  safely auto-detected — configure such a dongle explicitly with
  `use_ssl=False` / `--no-ssl` (per the design ruling on
  [#320](https://github.com/joyfulhouse/pylxpweb/issues/320)). Once TLS
  has negotiated on an instance it is never downgraded: a later
  `ssl.SSLError` retries TLS-only across the ladder (logged as
  warnings) and, if exhausted, fails the `connect()` call as
  `TransportConnectionError` — never falling back to plaintext. The
  cheap `check_link()` health probe reuses the last-known channel state
  (plaintext until TLS has proven) rather than TLS-probing inside its
  short budget, and logs when it connects plaintext before
  auto-detection has run. TLS is capped at 1.2 (`ssl` PSK callbacks do
  not apply to TLS 1.3). On Python < 3.13 (stdlib `ssl` lacks TLS-PSK)
  AUTO uses plaintext without error; only forced `use_ssl=True` raises.
  `pylxpweb-modbus-diag` gained `--use-ssl` / `--no-ssl` flags (default:
  auto-detect), honored by both the default collection mode and
  `--battery-probe`.
  `use_ssl` sits after `timeout` in the `DongleTransport` signature and
  after `inverter_family` in `DongleCollector`, so pre-#314 positional
  callers are unaffected.

  **SECURITY NOTE**: the dongle's TLS-PSK scheme derives its key from a
  fixed value published in this source tree (and in vendor firmware)
  plus the dongle serial, which is printed on the device and broadcast
  in plaintext frames, with no certificate validation. It hides register
  traffic from passive on-path observers ONLY — it does not authenticate
  the peer, does not resist an active man-in-the-middle, and the key
  cannot be rotated. Do not treat `use_ssl=True` as making the link
  trustworthy.

### Changed

- **Minimum supported Python raised to 3.13**: required for TLS-PSK dongle
  support ([#314](https://github.com/joyfulhouse/pylxpweb/pull/314)), which
  uses `ssl.SSLContext.set_psk_client_callback` (Python 3.13+ only). This also
  raises the minimum Home Assistant version for consumers, since HA bundles
  its own Python runtime per release.

### Fixed

- **On-grid discharge SOC cutoff (H105) accepts 91-100%** (fixes
  [eg4_web_monitor #603](https://github.com/joyfulhouse/eg4_web_monitor/issues/603)):
  the canonical register definition, `set_battery_soc_limits` (cloud) and
  `set_on_grid_cutoff_soc` (Modbus) all capped the value at 90, which was
  the portal's arrow-button hint, not a firmware bound — the portal accepts
  a typed 95, the inverter stores it (reporter diagnostics, LXP-LB-US 10K)
  and rejects 101; the 96-100 span is inferred from that pair. Evidence is
  one model — other families are unconfirmed and the firmware exception
  remains the authoritative reject path. Users keeping batteries full ahead of outages could
  no longer set it from the integration. The 10% floor is unchanged (also a
  portal hint; unproven either way).

- **Dongle response validation keyed off the negotiated channel instead of
  the requested SSL policy**: PR #314 skipped the TCP-function byte
  cross-check whenever SSL was *requested*; it is now skipped only when TLS
  actually negotiated on the current connection, so an AUTO connection that
  fell back to plaintext still validates the TCP function byte of every
  response frame.

- **Dongle serial auto-detection no longer crashes on a garbage frame**:
  when the inverter serial is auto-detected from the first response, a
  frame whose serial bytes are not valid ASCII raised an uncaught
  `UnicodeDecodeError` instead of the transport's mismatch error, and an
  accepted serial kept its NUL padding (leaking into logs and outbound
  frames). The detected serial is now decoded defensively and must be 10
  printable ASCII characters; anything else rejects through the normal
  response-mismatch path.

## [0.10.0b5] - 2026-08-29

### Fixed

- **Unreported battery state of health is `None`, not a fabricated 100**
  ([#309](https://github.com/joyfulhouse/pylxpweb/issues/309), based on
  [#286](https://github.com/joyfulhouse/pylxpweb/pull/286) by @sjordan0228):
  a SoH byte of 0 means the BMS did not report, but every decode path rewrote
  it to 100 — indistinguishable from a genuinely healthy pack. All Modbus
  decode sites, the eg4_master/eg4_slave battery protocols, the cloud
  per-battery path, and the cloud-backed `Battery.soh` property now surface
  unreported SoH as `None`; `BatteryBank.min_soh`/`soh_delta` exclude
  unreported batteries, and `is_corrupt()` tolerates `None` while keeping the
  >100 canary.

- **GridBOSS Modbus discovery: serial number falls back to holding
  registers 2-6**
  ([eg4_web_monitor#593](https://github.com/joyfulhouse/eg4_web_monitor/issues/593)):
  the "serial at input registers 115-119" layout is inverter-family-specific —
  on MID/GridBOSS devices those registers are AC-couple ports 3-4
  lifetime-energy counters (`registers/gridboss.py`), which read as zeros on a
  unit with those ports unused, so local Modbus TCP discovery failed with
  "Failed to read serial number from device". `read_serial_number()` now falls
  back to holding registers 2-6 (`HOLD_SERIAL_NUM`, documented for every
  family) whenever the input-register decode is not a plausible serial —
  exactly 10 printable ASCII alphanumeric characters. The same plausibility
  check gates the holding-register result, so a partial or garbage holding
  decode is never adopted either; the pre-fallback input result is returned
  unchanged in that case, and a holding read that fails outright (restricted
  register map) is swallowed the same way rather than turning discovery into
  a hard failure. The fallback also honors the transport's
  `inter_register_delay` before switching from input (FC 04) to holding
  (FC 03) reads, matching the existing MID mixed-space read pattern — WiFi
  dongles corrupt payloads without that pause. This also stops a latent
  wrong-identity case: a
  GridBOSS *with* accumulated AC-couple energy at 115-119 could decode those
  bytes into printable garbage and silently adopt it as the device serial.

- **GridBOSS Modbus discovery: skip the parallel-config read (input
  register 113)**
  ([eg4_web_monitor#596](https://github.com/joyfulhouse/eg4_web_monitor/issues/596)):
  on MID/GridBOSS devices input registers 112-113 are the
  `ac_couple3_energy_total_l1` 32-bit lifetime counter
  (`registers/gridboss.py`), not parallel config. Once that counter passes
  6553.6 kWh the high word (113) goes nonzero and discovery decoded a bogus
  parallel role/phase/group (raw `0x0001` → "master", parallel number 0).
  `discover_device_info()` now leaves parallel fields at standalone
  defaults for GridBOSS and skips the holding 107-108 fallback as well.

## [0.10.0b4] - 2026-08-26

### Fixed

- **Bounded dead-link probe cost — poll interval no longer degrades to ~30s
  against a deaf local endpoint**
  ([eg4_web_monitor#587](https://github.com/joyfulhouse/eg4_web_monitor/issues/587),
  PR [#310](https://github.com/joyfulhouse/pylxpweb/pull/310)):
  when a local endpoint goes deaf (TCP accepts but never answers — the wedged
  dongle / Waveshare gateway failure mode), every coordinator refresh paid the
  transport's full read timeout chain (10s dongle response timeout; up to ~30s
  Modbus retry chain) as its link-down probe, which Home Assistant absorbs into
  the effective poll interval. Now: the probe rate-limit window is stamped at
  probe completion and backs off exponentially (4s base, 60s cap, reset on any
  success), and the Modbus/dongle transports expose a cheap single-attempt
  `check_link()` probe with a 2s budget that devices use while the link is
  down — the HTTP fallback keeps data flowing meanwhile. `HybridTransport`
  deliberately does not expose `check_link()`: it is its devices' HTTP
  fallback, and its own local-failure gating already keeps probes cheap.
- **Restored the hermetic `uv_build` release pin**
  (PR [#311](https://github.com/joyfulhouse/pylxpweb/pull/311)): Dependabot
  bumped `uv_build` past the version bundled in the digest-pinned offline
  build container, which would have broken the release build. The pin is
  reverted to match the container and Dependabot now ignores it; `main` is
  branch-protected requiring the `CI Success` check so red PRs can no longer
  merge.

## [0.10.0b3] - 2026-08-16

### Added

- **Runtime register-observer replacement and detach control**
  ([#284](https://github.com/joyfulhouse/pylxpweb/issues/284), PR
  [#285](https://github.com/joyfulhouse/pylxpweb/pull/285), release issue
  [#287](https://github.com/joyfulhouse/pylxpweb/issues/287)):
  the new runtime-checkable `RegisterObserverControl` capability lets callers
  use `set_register_observer(...)` on concrete local transports to replace or
  detach their synchronous register observer without reconnecting. Hybrid
  transports apply the change only to their local transport. Observations
  still being captured or queued for delivery are not sent to the previous
  observer after a change. Existing structural transport protocols remain
  unchanged, and observers remain synchronous callbacks that return `None`.

### Changed

- **EG4 slave register documentation and Z02T11 characterization coverage**
  (PR [#283](https://github.com/joyfulhouse/pylxpweb/pull/283)):
  corrects EG4 slave device-information register documentation and adds
  characterization coverage for existing Z02T11 decoding. There is no runtime
  behavior change.

- **Build backend pinned to `uv_build==0.9.30`**
  (PR [#297](https://github.com/joyfulhouse/pylxpweb/pull/297)):
  source builds require that exact PEP 517 backend, matching the release
  container's bundled uv version so the offline build cannot resolve a
  different builder. The pin was restored after a dependency-bump regression
  in PR [#304](https://github.com/joyfulhouse/pylxpweb/pull/304). Runtime
  dependencies and supported Python versions are unchanged.

### Fixed

- **Aging Modbus TCP sessions are proactively recycled**
  ([#288](https://github.com/joyfulhouse/pylxpweb/issues/288), PR
  [#290](https://github.com/joyfulhouse/pylxpweb/pull/290), forward-port PR
  [#295](https://github.com/joyfulhouse/pylxpweb/pull/295)):
  `ModbusTransport(..., session_max_age=...)` defaults to 3600 seconds with
  deterministic ±10% per-transport jitter; callers can choose another interval
  or `None` to disable age recycling. At each outer public operation boundary,
  the operation lock permits at most one reconnect and keeps a multi-read or
  read-modify-write operation on one session generation. Reconnects report
  `age-recycle`, `error-recycle`, or `disconnected-reconnect`; a failed dial
  imposes a 60-second cooldown. Terminal `async_shutdown()` closes without
  waiting on the operation lock and rejects later reuse. HYBRID falls back to
  HTTP after local failure, then retries and resumes local routing after its
  configured recovery interval.

### Security

- **Tag-bound, build-once release artifact promotion**
  ([#291](https://github.com/joyfulhouse/pylxpweb/issues/291), PR
  [#292](https://github.com/joyfulhouse/pylxpweb/pull/292)):
  the release workflow builds the wheel and sdist once, binds them to the
  source commit/tree and their SHA-256 digests, and requires TestPyPI
  project/version identity, exact filenames and index hashes, downloaded-byte
  rehashing, and a second index snapshot before promoting the same artifacts
  to PyPI from a published release tag. Default permissions are read-only;
  trusted-publishing OIDC is limited to the TestPyPI and PyPI publisher jobs
  declared against their respective repository environments.

- **Reviewed-merge release provenance binding**
  ([#296](https://github.com/joyfulhouse/pylxpweb/issues/296), PR
  [#297](https://github.com/joyfulhouse/pylxpweb/pull/297)):
  the tag-resident workflow requires current main's reviewed two-parent release
  commit and a tree matching the CI-tested PR head. Its digest-pinned uv/Python
  container builds from a read-only source mount without network access; source
  and distribution attestations are verified before package-index staging.

- **Provenance-bound PyPI recovery for closed publications**
  ([#299](https://github.com/joyfulhouse/pylxpweb/issues/299), PR
  [#303](https://github.com/joyfulhouse/pylxpweb/pull/303)):
  when the release workflow finds the version already on PyPI, it classifies
  the closed publication state as exact-complete, partial, mismatch, yanked,
  extra, competing, or uncertain instead of failing opaquely. Recovery
  rediscovers the run-scoped sealed artifacts and verifies their attestations,
  and publishes the full sealed wheel/sdist set only when the version is
  wholly absent from the index — never topping up a partial publication
  (partial is terminal), rebuilding, republishing exact-complete state, using
  production `skip-existing`, or broadening publisher authority; evidence gaps
  and remote conflicts fail closed through uncertain. An unprivileged terminal
  verify-pypi job confirms the final index state, and the recovery runbook is
  documented in `.github/WORKFLOWS.md`.

## [0.10.0b2] - 2026-08-15

### Added

- **Opt-in raw-register observation for local transports**
  ([#279](https://github.com/joyfulhouse/pylxpweb/issues/279), PR
  [#280](https://github.com/joyfulhouse/pylxpweb/pull/280), release issue
  [#281](https://github.com/joyfulhouse/pylxpweb/issues/281)):
  local transport constructors and public factories now accept an optional
  construction-time `register_observer`. After a public read succeeds, the
  observer receives immutable `RegisterObservation` and `RegisterSegment`
  values containing only the terminal winning segments from that read's
  coalesced or fallback plan; failed and discarded partial attempts are not
  published. Observer failures are isolated from transport behavior and
  reflected only by the redacted, monotonic
  `register_observation_error_count`. Observation reuses the Modbus reads
  already performed by the public operation and issues no additional Modbus
  reads. The API does not retain or publish downstream snapshots.

## [0.10.0b1] - 2026-08-14

### Added

- **Public transport-capability injection for local and hybrid attachment**
  ([#275](https://github.com/joyfulhouse/pylxpweb/issues/275), PR
  [#276](https://github.com/joyfulhouse/pylxpweb/pull/276), release issue
  [#277](https://github.com/joyfulhouse/pylxpweb/issues/277)):
  `Station.attach_local_transports(..., transport_factory=...)` now accepts a
  caller-supplied `TransportFactory` for matched inverter and MID-device
  configurations. The public lifecycle retains only the returned
  `TerminalInverterTransport` capability, connects it after serial matching,
  and terminally closes it during detach, replacement, cancellation, and
  failure cleanup. The existing config-only API and `AttachResult` behavior
  remain compatible, while callers can keep exclusive ownership of the raw
  transport behind their injected capability.

## [0.9.39b11] - 2026-08-12

### Added

- **Holding register 179 bit 15 is mapped as `FUNC_ON_GRID_ALWAYS_ON`**
  ("Grid Always On",
  [eg4_web_monitor#559](https://github.com/joyfulhouse/eg4_web_monitor/issues/559),
  PR [#270](https://github.com/joyfulhouse/pylxpweb/pull/270)), together with a
  per-family register-179 contract test that pins the bit layout so a silent
  wrong-bit regression fails loudly. The pin was made on the EG4 mobile app's
  `Local12KSetFragment.getBitByFunction` name→bit resolver (4-for-4 against
  confirmed anchor bits 3/7/9/10) and is now **hardware-proven**: on
  2026-08-12 a portal toggle flipped the local raw value `0x1048 → 0x9048` —
  exactly a single-bit XOR of `0x8000` — with a clean restore verified via
  both cloud and local reads on a FlexBOSS21 (`52******81`). The evidence
  grade in the register-table comment is upgraded accordingly.

## [0.9.39b10] - 2026-08-08

### Changed

- **Input register 123 is no longer published as generator power on the
  EG4_OFFGRID family, and "using generator" no longer derives from it**
  ([eg4_web_monitor#544](https://github.com/joyfulhouse/eg4_web_monitor/issues/544)).
  Decoding a 12000XP's own firmware (`ceaa-0709`) showed the Modbus FC04
  handler for register 123 returns a word of the ARM comms processor's own RAM
  that a timer task increments once per second with no bound check, so it wraps
  at 65536 — seconds since boot, not watts. A whole-image writer audit found
  only that increment and the power-on clear; no DSP measurement path reaches
  it. The reporting user saw 28,646 W with nothing connected to the GEN port,
  and their two samples fit the wrap with zero free parameters
  (`(5610 − 28646) mod 65536 = 42,500 s`, within 33 seconds of the real
  interval between captures).

  - `generator_power` now returns `None` on positively-identified EG4_OFFGRID.
    Other families — including an **unresolved** one — are unchanged, so a
    transient feature-detection failure cannot blank a genuine measurement.
  - `is_using_generator` is derived from the GEN terminal's own voltage and
    frequency (registers 121/122, genuine measurements on every family that
    read 0 with nothing attached) instead of `generator_power > 0`. That
    predicate was wrong on **both** families: on EG4_OFFGRID the counter pinned
    it True until the 16-bit wrap, and on EG4_HYBRID register 123 reports
    whatever crosses the *multiplexed* GEN terminal — including AC-coupled PV,
    measured at ~3 kW on a FlexBOSS21 with no generator anywhere on site. The
    property now means "GEN input is energised", not "drawing power"; a running
    but unloaded generator answers True. The portal's `_12KUsingGenerator` flag
    is still used where the measurements are genuinely absent.
  - `ac_couple_power`'s fallback to register 123 is gated off for EG4_OFFGRID.
    Registers 121/122/153 and 123 sit in different read blocks, so a partial
    local read could lose 153 while keeping 123 and republish the counter as
    tens of kW of "AC couple power". Register 153 is confirmed present on that
    family ([eg4_web_monitor#196](https://github.com/joyfulhouse/eg4_web_monitor/issues/196)
    measured `I153 = 1409 W` tracking cloud `acCouplePower`), so the fallback
    bought it nothing.

  Register-map descriptions for 123–126 are updated with the firmware findings.
  The long-standing UNVERIFIED note on 124/125/126 is **resolved**: 124 is
  byte-assembled from a frame metadata byte plus a local status bitmask, and
  125/126 are the two halves of one 32-bit status word — which is why a
  reported "lifetime" of 135,494.5 kWh decodes to the bit pattern `0x0014ACC1`,
  whose low word `0xACC1` also appeared on a *different* 12000XP in #196 five
  months earlier.

### Fixed

- **Firmware chains no longer stall on a component that is already at the
  target version**: `standardUpdate/run` takes no component selector, so the
  server chooses which component a run installs. On a partially upgraded
  device it can choose one that is already current — that run downloads and
  flashes normally but cannot move the version string. The orchestrator
  treated the first unchanged version as a dead chain and aborted, so the
  component that actually needed upgrading never ran and every retry
  reproduced the same loop (a 6000XP stuck at `ccaa-1E1415` with target
  `ccaa-1E1515`, [eg4_web_monitor#353](https://github.com/joyfulhouse/eg4_web_monitor/issues/353)).
  `run_firmware_update_to_completion` now tolerates a bounded number of
  consecutive steps that ran without changing the version
  (`no_progress_grace`, **default 2**), and only when that step's OWN start was
  observed installing — evidence attributed to our start POST, not any
  in-progress row for the serial, since a leftover row from an earlier run
  reads identically — and did not report FAILED. **Honest residual: this
  converges only while the server does not select more than
  `no_progress_grace` already-current components in a row.** The default is 2
  rather than 1 because a device can have several already-current components
  and the server picks the order; with 1, a device whose first two selections
  are already-current fails with the identical symptom one step later. The
  same number sets the blind-reflash exposure on a genuinely stuck device:
  `no_progress_grace + 1` accepted writes (3). A step only counts as progress
  if it reaches a version state not already seen in this run, so a check
  endpoint flapping between two stale snapshots cannot reset the grace
  indefinitely. Accepted update steps stay bounded by `max_steps`, and refused
  starts are separately capped per step so the write endpoint cannot be called
  without bound inside the busy budget. The `needRunStep2..5` flags are logged
  (not used as a gate — their firmware semantics remain unverified) so the next
  field report captures them.
- **Convergence is corroborated against the device, not inferred from the
  check endpoint alone**: `checkUpdates` answers an up-to-date device with
  success:false "already the latest version", which the client synthesizes
  into a record whose installed version is EMPTY — so neither trusting that
  answer (a partially upgraded device reads as success) nor rejecting it (a
  genuinely converged device reads as FAILURE, at the exact moment it
  succeeded) is correct on its own. The orchestrator now reads the device's
  actual `fwCode` from the runtime endpoint to decide: on the target →
  converged; still on the version the run started from → the answer was
  transient, keep going rather than abandoning the chain; unreadable →
  reported as indeterminate with a message that says to verify the version on
  the device, not one that implies failure. Version comparison is
  case-insensitive, and a device that demonstrably moved is accepted even if
  it does not string-match the target, because the target can be a
  reconstruction the server never echoes. That movement test compares the
  runtime code against a baseline read from the SAME endpoint at the start of
  the run: comparing it against the check endpoint's version string would be
  a cross-source comparison, and if the two shapes ever differed by more than
  case, "not equal" would be permanently true and every sentinel would report
  converged on its first occurrence. Without a same-source baseline the run
  reports indeterminate rather than treating inequality as movement.
- **Mid-chain activity attribution no longer demands a new status row**: the
  stale-row guard added for the previous release compared each step's status
  row against a pre-POST snapshot. That is right for the FIRST step, where the
  threat — a leftover row from an earlier run — actually lives, but on a
  portal that keeps one row per update session and updates it in place, step 2
  would find an unchanged in-progress row, be refused the grace, and fail with
  the original reported symptom. From step 2 onward an in-progress row is this
  run's own activity and counts; the grace and step budget bound it regardless.
- **An opening "already up to date" answer in the sentinel shape is confirmed
  before it is believed**: the pre-flight check returned success on "no update
  available" with no corroboration, so a partially updated device whose first
  check blinked was told it needed no update at all. An empty-version answer
  now gets one confirming re-check after a short delay; both agreeing reports
  up-to-date, disagreement proceeds into the chain. A concrete version with
  nothing newer is still trusted on one read. Residual: two consecutive blinks
  would still slip through — this is a confirmation, not a proof.
- **A transient failure to read back the device's version no longer reports a
  successful update as failed**: the corroboration read is retried a bounded
  number of times before settling on indeterminate, because the most likely
  moment for it to fail is while the device reboots after its final component
  — exactly when the update has in fact succeeded. The pre-run baseline read
  gets the same retry: run start is a transient-failure moment in its own
  right (a device recovering from an earlier attempt), and a failed baseline
  disables the movement check for the entire run. `ValidationError` is caught
  alongside API errors, since `fwCode` is a required field and a device
  omitting it mid-reboot would otherwise raise straight out of the install
  action.
- **Convergence now requires evidence, not just the absence of an update**:
  "no update available" was treated as success, and an empty installed version
  in the up-to-date sentinel was backfilled with the target — so a device still
  sitting on the old firmware could be reported as successfully updated to a
  version it never reached, silently reintroducing the partial upgrade this
  release exists to fix. Convergence now requires a concrete installed version
  equal to the target the run set out to reach (pinned from the first check, so
  a later answer cannot redefine the goal); anything else is reported as a
  possible partial upgrade with only what is actually known.
- **A device that is busy before the update starts now fails fast**: busy
  tolerance was introduced for inter-component settling of a chain already in
  flight, but it also applied before the first step, so a device still
  recovering from an earlier update held the caller for the whole retry budget
  (~5 minutes of "Installing") before failing. Busy responses — from the
  eligibility probe or the start call — now return immediately while
  `steps_run == 0`, with a message saying the device is busy and to retry
  shortly. The deliberate mid-chain tolerance is unchanged and now runs on its
  own wider budget (`busy_grace`, default 900s, bounded by `step_timeout`),
  because a component reboot can outlast the post-start visibility grace and
  giving up there strands the device mid-chain. Busy classification is now
  matched against the known busy codes instead of any message containing
  "updating": a permanent failure like "Failed updating firmware: invalid
  checksum" was being retried for the whole budget and then reported as "device
  remained busy", burying the real cause — which mattered more once that budget
  tripled. Classification is two-stage: failure prose (failed/error/invalid/
  checksum/corrupt/timeout) is permanent even when the message also says
  "updating"; otherwise any busy/updating wording counts as busy, so portal
  phrasings nobody has catalogued (`systemBusy`, "Device is updating, please
  try again") are still waited out rather than aborting a chain that would
  have succeeded moments later. Classification runs on the SERVER's message,
  with the client's wrapper stripped first: `LuxpowerClient` raises
  "API error (HTTP {status}): {msg}" and "Unexpected error: {msg}", both of
  which contain the word "error" — so classifying the wrapped string matched
  the wrapper, ruled every busy response permanent, and left the busy path
  dead in production while unit tests injecting a bare "deviceBusy" passed. A `notAllowedInParallel` eligibility refusal is
  surfaced at once instead of polled for the full budget, worded as a likely
  parallel-group conflict to retry after — our own run can induce it, so it is
  not claimed to be permanent.
- **An "already the latest version" refusal mid-chain no longer surfaces as a
  raw error**: if the check endpoint lags a successful final step past the
  settle window, the no-progress grace can ask for one step too many. The
  refusal now triggers a forced re-check, and convergence is reported only if
  that check agrees no update remains; otherwise the run reports a possible
  partial upgrade with the real installed version, because the two endpoints
  can genuinely disagree and a false success would hide exactly the failure
  this fix is about. Before any step, the same response still propagates — that is a
  genuine disagreement between the check and run endpoints about a device we
  have not touched.
- **`FUNC_TAKE_LOAD_TOGETHER` moved from register 110 bit 5 to bit 10**
  (hardware toggle-verified, [#242](https://github.com/joyfulhouse/pylxpweb/issues/242)).
  EG4's cloud decode names this flag while ant0nkr/lxp_modbus put a
  CT-sample-ratio field at bits 5-6 and TakeLoadTogether at bit 10. The only
  live read available had bits 5 AND 10 both set (raw `0x0420`), so it could
  not separate the two layouts, and the flag was left decode-only with LOCAL
  writes blocked. A 2026-08-01 capture on an 18kPV settles it: driving EG4's
  own cloud `functionControl` **by name** — the server picks the bit, we only
  read the raw register — moved raw `1056 -> 32` on False and back to `1056`
  on True. That is a single bit-10 delta (`0x0400`), byte-perfect on restore,
  with bit 5 unmoved throughout. Bit 5 becomes a `FUNC_110_BIT5` placeholder
  (decode-only) rather than taking lxp_modbus's CT-ratio name, because a
  multi-bit sample-ratio field must never be exposed as a writable bool.
  The two sources were never really in conflict: EG4's decode reports the
  NAME, and its server resolves that name to bit 10 — the same way #476's
  bit-14 green-mode result vindicated the lxp_modbus lineage layout.
- **`FUNC_TAKE_LOAD_TOGETHER` is writable again over LOCAL transports**: with
  the position pinned it no longer needs the disputed-write guard, so
  `DISPUTED_WRITE_BLOCKED_PARAMS` is now empty. The guard mechanism and its
  `write_named_parameters` check stay in place — register 110 alone has
  produced two of these disputes — and a test pins both that the set is empty
  and that it would still refuse a write if repopulated.

## [0.9.39b5] - 2026-07-27

This section accumulates the whole 0.9.39 beta line: b1 through b4 were tagged
without their own changelog sections, so their entries are collected here rather
than re-attributed. New in **b5** specifically: the battery RS485 short-read
guard and its clamped-slave handling, green-mode helpers on transport-created
LOCAL instances, the `get_event_list` response-shape correction, per-branch
register-mapping isolation, and the disputed-bit write refusal.

### Fixed

- **Battery RS485 transport now rejects truncated register responses**:
  `BatteryModbusTransport._read_registers` returned however many registers
  pymodbus decoded from the response's own byte count, with no check against
  the requested count — the same hole closed on the inverter transports in
  [#203](https://github.com/joyfulhouse/pylxpweb/pull/203). A short read was
  decoded as if complete, silently producing wrong battery values. A short
  response is now treated like any other failed read: the runtime block fails
  the unit for that cycle, and an extra block is dropped whole rather than
  partially decoded. The next full read recovers normally (no latching —
  battery block sizes are protocol-fixed, so a short read is truncation, not
  a firmware-capability signature).

  Dropping a block whole is not the same as reporting no data. `BatteryData`
  has no nullable cell fields and consumers publish them directly (the Home
  Assistant integration maps them straight onto sensors), so a dropped master
  cell block (regs 113-128) reaches users as readings, not as unavailable.
  It yields `cell_voltages` of sixteen 0.000 V entries; a 0 V min/max
  wherever the dedicated max/min cell registers 37/38 also read zero; and,
  through `decode_with_slaves`, a master voltage that reverts to register 22
  — the bank MINIMUM, not the master's own sum-of-cells.

  The first two are implausible enough to notice, which is the intended
  trade: a plausible wrong min/max computed over the surviving fragment is
  replaced by an obvious 0.0. The voltage fallback goes the other way — it
  swaps an obviously wrong fragment sum for a plausible number that is
  silently the wrong quantity. Dropping the block is still the right call,
  but it buys detectability, not correctness. Beyond a DEBUG log line the
  library gives callers no signal that a block was dropped; bounded per-unit
  health reporting is tracked in
  [#248](https://github.com/joyfulhouse/pylxpweb/issues/248).

  The guard also closes a latent cache-poisoning path. `detect_protocol`
  classifies a unit as master when at most 2 of registers 0-18 are non-zero,
  and `_get_protocol` caches that verdict for the life of the transport. A
  runtime read truncated inside that range made a slave look like a master
  permanently, so every later read of that unit decoded against the wrong
  register map. A read truncated inside registers 0-18 now returns before
  detection is reached.

- **Battery RS485 runtime read no longer discards slaves that clamp the
  read**: the 42-register initial runtime read is a speculative union of both
  maps — the master map runs to reg 41, the slave map only to reg 38 — so on
  every slave 3 registers are requested that are never decoded. A BMS that
  range-clamps a read past its last implemented register instead of answering
  ILLEGAL DATA ADDRESS would have had a fully decodable 39-register response
  rejected wholesale, every cycle, turning a working battery into a
  permanently missing one. The initial read now requires only what the
  detected protocol actually decodes (39 for slave, 42 for master, derived
  from the protocol register maps); extra blocks keep the strict
  requested-count check, since those sizes are protocol-fixed. The floor is
  itself clamped to at least the 0-18 detection range, so protocol detection
  only ever runs on data complete through register 18 — a master clamped to
  39-41 registers is still detected, then rejected against its own
  requirement.
  requested-count check, since those sizes are protocol-fixed. The floor
  stays above the 0-18 detection range, so protocol detection still only ever
  runs on complete data.
  decoded as if complete, silently producing wrong battery values (e.g. half
  a cell-voltage block feeding min/max cell voltage). A short response is now
  treated like any other failed read for that unit/block: the runtime block
  fails the unit for that cycle and an extra block is skipped whole, so data
  is absent rather than wrong, and the next full read recovers normally (no
  latching — battery block sizes are protocol-fixed, so a short read is
  truncation, not a firmware-capability signature).
- **Green mode device helpers work without a cloud client**
  ([#243](https://github.com/joyfulhouse/pylxpweb/issues/243)):
  `BaseInverter.enable_green_mode`, `disable_green_mode` and
  `get_green_mode_status` dereferenced `self._client.api` unconditionally,
  so transport-created LOCAL instances (`client=None`) crashed with
  `AttributeError` even after #476 pinned `FUNC_GREEN_EN` to register 110
  bit 14 and made local reads/writes of that bit work. The helpers now
  preserve their historical, client-first route contract: a bare call on a
  cloud-created or HYBRID inverter uses the dedicated cloud endpoint even
  when a local transport is attached, while a clientless LOCAL inverter
  reads register 110 bit 14 and writes `FUNC_GREEN_EN` through the
  transport's named-parameter API. That named write holds the transport
  operation lock across the complete read-modify-write, preserving
  concurrent changes to other register-110 bits. The public method
  signatures are unchanged, so the Home Assistant HYBRID cloud fallback
  needs no integration change. A caller that must force LOCAL can use
  `inverter.transport.write_named_parameters`; a caller that must force
  cloud can use the `LuxpowerClient.api.control` green-mode endpoints.
  Successful writes invalidate the cached parameters, and with neither a
  transport nor a client attached the helpers raise a clear
  `LuxpowerDeviceError` instead of `AttributeError`. New constant
  `FUNC_SYS_BIT_GREEN_EN = 14` alongside the existing `FUNC_SYS_REGISTER`.
  The related transport-level gap —
  `HTTPTransport.write_named_parameters` turning a named bitfield update
  into a raw register-110 write that `ControlEndpoints` rejects — is noted
  on #243 and not changed here.

- **`get_event_list` docs corrected to the live response shape**
  ([#236](https://github.com/joyfulhouse/pylxpweb/issues/236)): the
  docstring (and the matching `EventListResponse` row schema in
  `docs/luxpower-api.yaml`) described fields the
  `/WManage/api/analyze/event/list` endpoint never returns. Live validation
  (2026-07-16, inverter and GridBOSS serials) shows rows carry `recordId`
  (not `eventId`), `event` (not `eventCode`), `status` = `OPEN`/`CLOSE`
  (not `statusText` = `ACTIVE`/`RESOLVED`), `renormalTime` (not `endTime`,
  null while ongoing), plus previously undocumented `datalogSn` and
  `faultDuration`; `eventType` can also be `MIDBOX_WARNING` on
  GridBOSS/MID serials. Rows also carry `plantName`, `eventTypeText`, and
  the slash-formatted `startSlashTime`/`renormalSlashTime` twins, all now
  documented. Timestamps are naive portal-local `YYYY-MM-DD HH:MM:SS` with
  no UTC offset, so the schema deliberately drops `format: date-time` (RFC
  3339 validation rejects the real values), and `eventType` is no longer
  modelled as a closed enum — the row schema documents the observed values
  and passes unknown ones through, matching what the description already
  promised. `status` (OPEN/CLOSE) loses its enum for the same reason — its
  unknown values are relayed verbatim too. Rows are
  `additionalProperties: true`; the shape is open. A unit test pins the
  docstring's field list to the YAML schema's, so the two hand-maintained
  copies cannot drift apart again — that drift is what produced this bug.
  Doc-only — the method returns the raw dict, so no behavior change.

  The EG4 integration's `docs/api/openapi.yaml` carried the same contradictory
  `eventType` enum and is being corrected to match; these two copies of the
  schema are meant to agree, and the intended direction of convergence is
  "observed values, not a closed enum".
- **Green/off-grid mode moved to its real register bit — register 110 bit
  layout unified lineage-wide**
  ([eg4_web_monitor#476](https://github.com/joyfulhouse/eg4_web_monitor/issues/476),
  also the unexplained tail of
  [eg4_web_monitor#194](https://github.com/joyfulhouse/eg4_web_monitor/issues/194)):
  a live 18kPV toggle test (2026-07-21) proved `FUNC_GREEN_EN` lives at
  register 110 **bit 14** (raw 1056 ↔ 17440, single-bit delta, EG4 cloud
  decode in lockstep), not the bit 8 the local table claimed — so every
  LOCAL/HYBRID green-mode write flipped a PVCT-sampling config bit while
  reporting success, and local reads never reflected the real state. Both
  hardware-toggle-tested families (18kPV #476, 12000XP PR #220) match the
  lxp_modbus `H_FUNCTION_ENABLE_3` lineage layout, so the base and
  `EG4_OFFGRID` register-110 tables are now one shared
  `REGISTER_110_PARAM_KEYS` (green 14, Battery ECO 15, buzzer 7; disproven
  or unverified slots demoted to `FUNC_110_BITn` placeholders — the removed
  local decode keys `FUNC_GO_TO_OFFGRID`, `BIT_WORKING_MODE`,
  `BIT_PVCT_SAMPLE_TYPE`, `BIT_PVCT_SAMPLE_RATIO` and `BIT_CT_SAMPLE_RATIO`
  were never hardware-verified positions). The EG4_OFFGRID "green is
  cloud-only" restriction is lifted: with the bit pinned, local reads and
  writes work on every family. `OFFGRID_REGISTER_110_PARAM_KEYS` remains as
  a back-compat alias of the unified list.
- **Every register-mapping branch now returns an isolated copy**
  ([#245](https://github.com/joyfulhouse/pylxpweb/issues/245)):
  `get_register_to_param_mapping()` handed back the live module-level dict
  *and its per-register lists* on every branch except `EG4_OFFGRID`
  (default, and `device_type="MIDBOX"`). Bit positions are list indices, so
  a caller mutating a returned list reordered bits process-wide for every
  subsequent named read and write. Measured at ~4.5 us per copy over 86
  registers — noise beside the Modbus round-trip it precedes — so the
  published `dict[int, list[str]]` return type is unchanged.
- **Writes to disputed bit positions are refused**
  ([#242](https://github.com/joyfulhouse/pylxpweb/issues/242)):
  `write_named_parameters` raises `ValueError` for
  `FUNC_TAKE_LOAD_TOGETHER`, whose register-110 bit is claimed at 5 by
  EG4's own decode and at 10 by ant0nkr/lxp_modbus, with the one live read
  that could separate them showing both bits set. Reads are unaffected and
  keep EG4's name. **This is local-transport only** — the cloud
  functionControl endpoint writes by name and EG4 resolves the bit itself,
  so that path is unaffected and still works. Nothing in this library or
  the EG4 integration writes the key, so no caller changes behaviour.
- **`FUNC_<register>_BIT<n>` placeholders are now decode-only**:
  `write_named_parameters` raises `ValueError` for them instead of
  read-modify-writing the bit. The placeholders exist so reads decode a
  register honestly rather than mislabelling unverified bits; letting a
  caller write one would flip an unidentified device setting — the exact
  failure mode of #476, under a new name. Reads are unaffected.
- `_offgrid_register_to_param_keys()` now copies the per-register key lists
  as well as the outer dict, so a caller mutating the returned mapping can
  no longer corrupt the shared module-level table (its docstring already
  promised this).

- **Post-outage lifetime-energy catch-up deltas no longer rejected as spikes**
  ([eg4_web_monitor#479](https://github.com/joyfulhouse/eg4_web_monitor/issues/479)):
  while a device is offline the portal serves its lifetime counters frozen, so
  on reconnect the true value arrives as one large but legitimate catch-up
  delta — previously rejected by the monotonicity cap (`rated_kw * 1.5` per
  cycle) five times before the upward self-heal accepted it. The cap now widens
  with the time since a counter last increased on a committed read, but only
  when outage evidence is armed: a cloud runtime payload flagged `lost`
  (inverters, and GridBOSS via the newly modeled `MidboxRuntime.lost` field —
  previously dropped by pydantic) or a transport link-down transition. Idle
  devices keep the tight always-on corruption canary, and 0xFFFF-scale jumps
  exceed even the widened cap.

### Removed

- **Five register-110 local decode keys**: `FUNC_GO_TO_OFFGRID`,
  `BIT_WORKING_MODE`, `BIT_PVCT_SAMPLE_TYPE`, `BIT_PVCT_SAMPLE_RATIO` and
  `BIT_CT_SAMPLE_RATIO` no longer appear in local (Modbus) reads of
  register 110. The 2026-07-21 18kPV toggle test disproved their bit
  positions — a local read reporting them was reporting fiction — and the
  affected bits are now `FUNC_110_BITn` placeholders. This drops published
  canonical names from `HOLDING_BY_NAME` / `HOLDING_BY_API_KEY` /
  `PARAM_KEY_TO_REGISTER`, so it is a breaking change for any caller that
  reads these keys from a **local** transport: they now get nothing rather
  than a wrong value. No consumer in this library or the EG4 integration
  bound to them, and the cloud API is unchanged — it still returns its own
  keys, which remain listed in `GRIDBOSS_PARAMETERS`.

### Added

- **Inverter AC couple start/stop SOC (cloud)**
  ([eg4_web_monitor#352](https://github.com/joyfulhouse/eg4_web_monitor/issues/352)):
  `ControlEndpoints.set_inverter_ac_couple_start_soc` /
  `set_inverter_ac_couple_end_soc` write the inverter's own
  `_12K_HOLD_AC_COUPLE_{START,END}_SOC` holdParams, and
  `get_inverter_ac_couple_soc_limits` reads both back — enabling the reporter's
  grid↔AC-couple transition script on the EG4_OFFGRID family. Distinct from the
  GridBOSS/MID per-port `set_ac_couple_start_soc`. START accepts 0-100 %; END
  accepts 0-100 % **or exactly 255**, the observed disabled / "never stop"
  sentinel (four factory-state register probes read END=255 paired with
  START=100). The getter returns `dict[str, int | None]` — `None` for an absent
  or non-numeric param, since 0 is itself a legal SOC. Cloud-only: the LOCAL
  Modbus register is not pinned (the SNA12K-US probe cannot separate the SOC
  params from the `FUNC_LSP_BYPASS` bitfield block; addresses await a live LOCAL
  probe).
- **Inverter AC couple enable/disable (cloud)**
  ([eg4_web_monitor#471](https://github.com/joyfulhouse/eg4_web_monitor/issues/471)):
  `ControlEndpoints.set_inverter_ac_couple_enabled` toggles the inverter's own
  `FUNC_AC_COUPLING_FUNCTION` via the functionControl endpoint — de-energizing
  the AC-coupled smart-port source at any battery level, independent of the
  start/stop SOC window above. Distinct from the GridBOSS/MID per-port
  `FUNC_AC_COUPLE_EN_{n}` (`enable_ac_couple` / `disable_ac_couple`).
  `get_inverter_ac_couple_soc_limits` now also returns `"enabled": bool | None`
  (widening its return type to `dict[str, int | bool | None]`) — `None` for an
  absent or unparseable param, never a fabricated `False`. Cloud-routed: the
  Luxpower doc places the param at holding register 179 bit 11 (candidate, not
  yet pinned by the raw↔named lockstep standard — a LOCAL path is a follow-up).

## [0.9.38] - 2026-07-13

Stable release consolidating the 0.9.38 beta line (b1–b4) plus a dongle
log-noise fix.

### Added

- **Multi-step firmware update orchestrator** `run_firmware_update_to_completion()`
  (b1, [eg4_web_monitor#353](https://github.com/joyfulhouse/eg4_web_monitor/issues/353)):
  chains check → eligibility → start → poll → re-check for devices whose firmware
  advances one component per run (6000XP), with a step budget, per-step timeout,
  FAILED-step abort, and a no-progress guard.
- **Quick Charge local paired-frame start** (b3, [#229](https://github.com/joyfulhouse/pylxpweb/pull/229)):
  `enable_quick_charge` over a local transport writes the register-233 activation
  and register-234 duration as one contiguous Modbus frame (portal-equivalent),
  with fallback to the activation-bit-then-duration path.

### Fixed

- **Firmware progress polling replayed a stale idle status** (b2): every progress
  poll now bypasses the throttled status cache.
- **Battery-temperature 0x7F sentinel rejected whole payloads**
  (b1, [eg4_web_monitor#348](https://github.com/joyfulhouse/eg4_web_monitor/issues/348)):
  the 127 sentinel from a no-BMS secondary is normalized to unknown for that
  field only, leaving the corruption canary intact.
- **Smallest valid daily-energy increments rejected**
  (b1, [eg4_web_monitor#346](https://github.com/joyfulhouse/eg4_web_monitor/issues/346)):
  the spike filter compares quantized floats with tolerance.
- **Large battery-bank current canary**
  (b4, [#230](https://github.com/joyfulhouse/pylxpweb/pull/230), [eg4_web_monitor#367](https://github.com/joyfulhouse/eg4_web_monitor/issues/367)):
  the flat 500 A cap is replaced by a count-scaled bound (150 A/battery, 500 A
  floor, 2000 A ceiling, using the larger of the reported and present counts) so
  a 9-battery bank's genuine ~750 A no longer reads as corruption.
- **Dongle read-failure log noise** ([#231](https://github.com/joyfulhouse/pylxpweb/pull/231)):
  transport read-failure double-reports demoted from ERROR to DEBUG (the device
  layer owns user-visible logging).

### Changed

- **AC-charge enabled bit read via the transport/cloud-aware helper** (b2) so
  cloud mode reads it correctly.
- **PV Start Voltage cloud read**
  (b1, [eg4_web_monitor#359](https://github.com/joyfulhouse/eg4_web_monitor/pull/359)):
  reads correctly in cloud mode without double-scaling.

## [0.9.38b2] - 2026-07-11

## [0.9.38b1] - 2026-07-11

### Added

- **`run_firmware_update_to_completion()` multi-step firmware orchestrator**
  ([eg4_web_monitor#353](https://github.com/joyfulhouse/eg4_web_monitor/issues/353)):
  some devices (6000XP) require `standardUpdate/run` once per firmware
  component — the portal/mobile app chain the calls, but a single
  `start_firmware_update()` left the device on a partial version
  (`ccaa-1E1415` instead of `ccaa-1E1515`). The new
  `FirmwareUpdateMixin.run_firmware_update_to_completion()` loops
  check → eligibility → start → poll → re-check until the device converges,
  bounded by a step budget (5, the API's `needRunStep5` maximum), a per-step
  timeout, and a no-version-progress abort so a stuck chain never loops
  writes. Returns the new `FirmwareUpdateRunResult` model (success,
  converged, steps_run, message, final_version).

### Fixed

- **Firmware "latest version" dropped leading prefix bytes on 3-component
  versions** ([eg4_web_monitor#353](https://github.com/joyfulhouse/eg4_web_monitor/issues/353)):
  `FirmwareUpdateInfo.from_api_response` built the update target as
  `{code.split('-')[0]}-{lastV1}{lastV2}`, which truncated 6000XP-class codes
  carrying a third leading version byte (`ccaa-1E1415` showed the target as
  `ccaa-1515` instead of `ccaa-1E1515`). The current `v1`/`v2` hex pair is
  now verified to occupy the trailing 4 characters and exactly those are
  replaced, preserving any prefix; unverified layouts keep the legacy
  construction.

- **Legacy cloud bitfield writes silently no-opped** ([#223](https://github.com/joyfulhouse/pylxpweb/issues/223)):
  `set_standby_mode` (reg 21), `set_ac_charge` (reg 21) and
  `set_ac_charge_type` / `get_ac_charge_type` (reg 120) did a full-register
  read-modify-write through the deprecated `read_parameters`/`write_parameters`
  pair. In cloud mode the read never matched the `reg_N` key shape (so it
  computed from `0`) and the raw bitfield write was rejected by
  `control.write_parameters`, so the calls returned `False`/no-opped. They now
  route through the transport↔cloud register-bit helpers — `control_function`
  (reg 21 named bits) and `control.{set,get}_ac_charge_type`
  (`BIT_AC_CHARGE_TYPE`) in cloud mode, and an atomic on-device
  read-modify-write in transport mode. The shared helper suite
  (`_cloud_param_key`, `_read`/`_write_modbus_register`, `_get_register_bit`,
  `_set_modbus_register_bit`) moved from `HybridInverter` up to `BaseInverter`.
- **Dongle teardown left the socket half-open**: `_teardown_connection` closed
  the writer without awaiting `wait_closed()`, so a stale socket could block
  the next reconnect (the dongle allows one connection at a time). It is now
  async and awaits `wait_closed()` under a 5s timeout, serialized on
  `_connect_lock` (via an unlocked `_close_connection` helper for `connect()`,
  which already holds the lock) so the awaited close can't overlap a concurrent
  `connect()` dialing the single TCP slot.
- **AC-charge partial-write left a stale parameter cache**: `set_ac_charge`
  now invalidates `_parameters_cache_time` as soon as the enable bit is written,
  so a subsequent power/SOC value-write failure can't leave
  `refresh(include_parameters=True)` serving the old reg-21 for the cache TTL.

### Changed

- **Transport-mode write failures on `set_standby_mode`, `set_ac_charge`, and
  `set_ac_charge_type` now raise `LuxpowerDeviceError`** instead of returning
  `False` (they previously used the deprecated `write_parameters` path). This
  aligns them with every other register-bit control operation, which already
  raise on a failed Modbus write. Cloud mode still returns `False` when the API
  rejects a write.

- Internal DRY refactors (no behavior change): `_op_guard()` async context
  manager collapses the reconnect-gate + op-lock preambles in the Modbus
  transport; `_param_float`/`_param_int_in_range`/`_write_named_parameter`/
  `_require_client` helpers on `BaseInverter`; `_raise_mismatch` in the dongle
  response parser; and `_init_input_coalescing()` shared by both transport
  constructors. Documented why the reg 66/74/82/103/202 canonical `scale`
  stays `NONE` (local reads use raw units; the cloud-write ÷10 lives in
  `CLOUD_WRITE_DIV10_REGISTERS`).

## [0.9.37] - 2026-07-07

### Fixed

- **Cloud raw-register writes never reached the inverter**
  ([eg4_web_monitor#48](https://github.com/joyfulhouse/eg4_web_monitor/issues/48) voltage-limit
  controls, historical `DATAFRAME_TIMEOUT`-style cloud write failures):
  `control.write_parameters(sn, {register: raw})` form-encoded a nested dict,
  which aiohttp serialises as `data=<reg>&data=<reg>` — the VALUES were
  dropped and the server rejected or ignored the malformed body. Rewritten to
  the portal's named singular write (`holdParam`/`valueText`): register
  addresses resolve to their cloud parameter names via
  `REGISTER_TO_PARAM_KEYS` with `ScaleFactor`-based value conversion (e.g.
  raw 595 → `"59.5"`). Bitfield and unmapped registers now raise `ValueError`
  instead of silently sending a bad body. Live-validated 2026-07-07 on a
  FlexBOSS21 (delta write → readback → restore on registers 228 and 158).
- **Registers 158/159 cloud write name corrected**: the server rejects
  `HOLD_AC_CHARGE_START/END_VOLTAGE` with HTTP 400; the accepted name is the
  read name `HOLD_AC_CHARGE_START/END_BATTERY_VOLTAGE` (live-validated).
- **Cloud schedule writes report partial failures**: `_set_schedule` ignored
  every write result except the last, so a failed start-boundary write
  followed by a successful end write returned success with a half-applied
  window. Both the `writeTime` and classic four-parameter paths now stop at
  the first failed write and return it.
- **Local schedule writes report failures**: `HybridInverter._set_schedule`
  ignored the boolean results of its two register writes and returned `True`
  unconditionally, masking firmware NAKs and link drops. It now returns
  `False` on the first failed write without touching the end register.
- **Dongle write ACK: empty acknowledgement no longer passes as success**:
  `_write_holding_registers` skipped echo validation entirely when the ACK
  payload was empty (for both FC06 and FC16), reporting success on a frame
  that confirmed nothing. Empty ACKs now raise `TransportWriteError`.
- **AC charge voltage limits use volts, not decivolts** (cloud API):
  `set_ac_charge_voltage_limits` wrote `str(voltage * 10)` (e.g. `"400"` for
  40 V) and `get_ac_charge_voltage_limits` divided the read by 10 — both wrong.
  Live-verified 2026-07-07 on a FlexBOSS21: the cloud takes and returns whole
  volts (`"40.5"` → readback 40.5 V). The setter now writes `f"{voltage:g}"`
  and the getter parses the reading as a float and returns volts unchanged
  (`get_ac_charge_voltage_limits` now returns `dict[str, float]`); the old
  `int(...) // 10` truncated whole-volt reads to a tenth and raised on
  fractional strings.

## [0.9.36] - 2026-07-06

_First stable release of the 0.9.36 line, consolidating 0.9.36b1–b28. The
entries below were accumulated during the beta cycle._


### Added

- **Configurable input-register block coalescing** ([eg4_web_monitor#254](https://github.com/joyfulhouse/eg4_web_monitor/issues/254)):
  new `max_input_block_size` parameter (40..125, default 40) on
  `ModbusTransport`, `ModbusSerialTransport`, `DongleTransport`,
  `TransportConfig`, and the factory functions. At the default the read
  pattern is byte-identical to previous releases (one read per
  `INPUT_REGISTER_GROUPS` entry). Larger values (multiples of 40
  recommended; 120 field-proven on DG dongle firmware 2.04–2.09) coalesce
  *adjacent/overlapping* register groups into consolidated reads — at 120
  the 8 inverter group reads become 4 (regs 0–112 in ONE transaction),
  cutting ~4 Modbus round-trips per poll per inverter for faster local
  polling. Safety: coalescing only merges spans already read today (the
  154–169 / 174–192 gaps are never bridged); the first failed or short
  coalesced read logs one WARNING, completes the same cycle via the plain
  grouped reads, and latches the transport back to grouped mode permanently
  (probe-once), so old dongle firmware that caps reads at ~40 registers
  degrades gracefully instead of hard-failing polling. GridBOSS/MID reads
  are deliberately not coalesced (>40-register midbox reads empirically
  failed on real GridBOSS hardware); the atomic 120-register battery block,
  PV4-6 extended reads, and input-register 210 are unchanged.

- **`BaseInverter.parameters_complete`** ([eg4_web_monitor#282](https://github.com/joyfulhouse/eg4_web_monitor/issues/282)):
  public flag reporting whether the LAST parameter fetch read every register
  range. After a partial/failed fetch it is `False` while `parameters` still
  holds last-known values for the failed ranges (sticky carry-forward below).
  Consumers — e.g. the HA integration's hourly parameter throttle — can use it
  to retry sooner instead of serving a degraded snapshot for a full interval.

- **Battery rotation-stall watchdog** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  the 2026-06-28 report pinned the firmware's battery page for ~9 hours with
  ZERO non-debug logs — every 120-register block read succeeded, so nothing
  warned while half the accumulated batteries silently served frozen data.
  `_log_battery_rotation_stall` now emits a WARNING when an accumulated
  battery has not been surfaced by the firmware past a page-count-scaled
  threshold — `max(45 min, pages x 15 min)`, calibrated on the #170
  12-battery/3-page system's ~30 min worst-case reappearance (so a 24-battery
  array warns at 90 min instead of spamming at 45) — and an INFO when that
  battery is surfaced again. Latching is **per battery per stall episode**
  (not one global latch): a permanent straggler, e.g. a physically removed
  battery that the never-evict accumulator keeps by design, cannot mask a
  later unrelated battery's stall. Covers only the success path (pinned page
  with successful reads); persistent block-read failures are surfaced by the
  per-cycle "Failed to read battery registers ... serving N accumulated"
  warning instead. HYBRID compensates via the supplemental cloud refresh; for
  LOCAL this warning is the only signal.

- **Raw round-robin battery page logging** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  the accumulator logs *virtual* slots and the merged register map hides which
  battery occupies each *physical* Modbus slot, so firmware round-robin rotation
  could not be characterized from debug logs. `_accumulate_battery_slots` now
  emits an `RR raw page: 0=<id> 1=<id> 2=<id> 3=<id>` line each read (physical
  slot → battery identity, before accumulation, with empty/truncated slots
  marked). Diffing this line across reads reveals the rotation cadence and what
  triggers a battery to enter/leave a physical slot — the signal needed to fix
  non-rotating-firmware systems that have no cloud fallback.

- **`.xls` data-export parser** — `parse_export(content: bytes) -> list[ExportDaySheet]`
  turns the bytes returned by `ExportEndpoints.export_data()` into per-day rows, and
  `ExportEndpoints.export_and_parse()` downloads and parses in one call (offloading the
  synchronous `xlrd` parse to a worker thread so it never blocks the event loop). The
  export is a legacy BIFF (`.xls`) workbook with one worksheet per day (the server caps
  it at 10 day-sheets); cell values come back as text, date-typed cells render as ISO
  `YYYY-MM-DD HH:MM:SS`, and duplicate column headers are disambiguated (`SOC`, `SOC.1`)
  so no column is silently dropped. Malformed input raises `LuxpowerAPIError`. Requires
  the optional `xlrd` dependency: `pip install pylxpweb[parse]`. (#181)

### Fixed

- **Battery firmware version string matches the cloud rendering** ([eg4_web_monitor#287](https://github.com/joyfulhouse/eg4_web_monitor/issues/287)):
  the local register decode formatted the packed version as `1.3` where the
  cloud API's `fwVersionText` reports `1.03` — HYBRID mode flapped the entity
  between the two spellings. The minor number is now zero-padded to two
  digits, matching both the cloud and the RS485 battery protocol's existing
  formatting.

- **A failed/partial parameter read no longer blanks previously-known parameters** ([eg4_web_monitor#282](https://github.com/joyfulhouse/eg4_web_monitor/issues/282)):
  `_fetch_parameters` swallowed per-range failures and then REPLACED
  `parameters` with the partial result — one misrouted WiFi-dongle response
  (`Failed to read registers 125-250`) wiped every parameter in registers
  125-249 (e.g. `HOLD_SYSTEM_CHARGE_SOC_LIMIT`, reg 227 — the reporter's
  "System Charge SOC Limit became unknown") — and stamped the parameter cache
  anyway, so the degraded snapshot persisted for the whole TTL. Both the
  transport (Modbus/dongle) and HTTP paths now merge a partial read OVER the
  last-known parameters (only successfully re-read ranges change; a fully
  successful read remains authoritative and prunes stale keys), stamp the
  cache only on a FULLY successful read (so the next `include_parameters`
  refresh retries), and log one INFO line naming the failed range(s).

- **A transient reg 96 = 0 no longer wipes accumulated batteries** ([eg4_web_monitor#282](https://github.com/joyfulhouse/eg4_web_monitor/issues/282)):
  the 5002+ individual-battery block read was gated on `battery_count > 0`
  (reg 96), which is known-unreliable (#170/#258). On a battery-bearing unit a
  transient 0 skipped the block read entirely — the never-evict accumulator
  was not consulted (its failure fallback only covers *raised* reads, not a
  gate skip) — so the bank was built with `batteries=[]` and every accumulated
  battery vanished for the cycle. Once anything has been accumulated the block
  is now read regardless of reg 96; genuinely battery-less units (nothing ever
  accumulated, e.g. a second parallel inverter with no BMS connection) still
  skip the read.

- **A failed battery block read no longer wipes individual batteries for the cycle** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  when the atomic 5002-5121 read failed (`Failed to read battery registers
  5002-5121, will retry next poll`) but the bms_data group succeeded,
  `read_all_input_data`/`read_battery` built a bank with `batteries=[]` that
  REPLACED the cached `_transport_battery` — every individual battery vanished
  for that cycle (in the 2026-06-28 incident all battery entities flipped
  unavailable at the exact second of the warning). The failure path now serves
  the never-evict accumulator's last-known blocks instead, with their honest
  stale `last_seen` stamps so the hybrid supplemental gate and the
  integration's freshness overlay still see exactly how old each battery is.
  A first-poll failure (nothing accumulated yet) still returns `None`.

- **Hybrid supplemental battery gate: co-frozen batteries no longer silence the cloud refresh** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  `_wants_hybrid_supplemental_battery` compared each battery's `last_seen`
  only *relative to the freshest sibling*, so when the WHOLE local battery
  feed froze (prolonged block-read failures, or every page pinned), the
  co-stamped batteries all sat within the window of each other and every one
  counted as "surfaced" — switching off the supplemental cloud fetch during
  exactly the outage it exists for. The gate now also checks the freshest
  stamp against the wall clock. The backstop threshold **scales with the
  battery cache TTL** — `max(2 min, TTL x 2.5)` — because the gate runs
  before each cycle's read (the newest stamp is always ~one poll interval
  old) and consumers pin the TTL to their poll interval, which is
  UI-configurable up to 300 s: a fixed 2-minute cutoff would have fired on
  every healthy slow-poll cycle, silently turning the supplement into an
  every-poll cloud fetch. Default installs (30 s TTL) keep the 2-minute
  floor, so a genuinely co-frozen feed still trips promptly.

- **HYBRID `>4`-battery cloud refresh no longer stalls after a battery briefly appears locally** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  the hybrid supplemental-battery gate (`_wants_hybrid_supplemental_battery`)
  counted every non-ghost transport battery as "surfaced", including ones the
  never-evict accumulator re-presents after the firmware stops rotating them into
  a slot. On non-rotating firmware a battery that entered a Modbus slot even
  *once* made `surfaced == cloud_count`, silencing the supplemental cloud fetch
  that kept it live — so it froze at its last value (the #258 reporter's 5th
  battery degraded from ~5-minute to hourly updates after midnight). A transport
  battery now counts as surfaced only when its `last_seen` is within
  `_SUPPLEMENTAL_BATTERY_STALE_AFTER` (2 min) of the freshest sibling — a
  relative, poll-interval-agnostic comparison — so a frozen cached battery no
  longer suppresses the cloud refresh. Pure-local and all-batteries-surfaced
  systems are unchanged (still no extra cloud calls).

- **Login no longer fails when the "last visited device" is a parallel group** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  on a parallel system the EG4 cloud may report the parallel GROUP (e.g.
  `serialNum="Parallel_A"`) as the account's `userVisitRecord`, which carries only
  `plantId` + `serialNum` and omits every device-specific field (`phase`,
  `deviceType`, `batteryType`, …). Those fields were declared required, so
  `LoginResponse.model_validate()` raised and **every** authenticated call failed
  (the consumer saw a hard login error and lost all cloud data). The
  `UserVisitRecord` fields — and `LoginResponse.userVisitRecord` itself — are now
  optional; the record is informational only and is not read anywhere, so
  tolerating the parallel-group shape cannot affect any caller.
- **Battery `last_seen` is now timezone-aware UTC** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  the round-robin accumulator stamped each battery's `last_seen` with a naive
  `datetime.now()` (OS-local). Consumers that interpret a naive datetime as their
  *own* timezone (e.g. Home Assistant) mis-computed battery freshness when the
  container timezone differed from theirs. `last_seen` is now stamped with
  `datetime.now(UTC)` so the value is unambiguous across process boundaries.
- **`Fault Code` / `Warning Code` no longer flicker to "unknown" on a dropped `bms_data` read** ([eg4_web_monitor#261](https://github.com/joyfulhouse/eg4_web_monitor/issues/261)):
  the inverter fault/warning registers (60-63, in the always-read `status_energy`
  group) are merged with their BMS fallback codes (regs 99-100, in the droppable
  `bms_data` group) "prefer the non-zero code". The merge was
  `inverter_code if inverter_code else bms_code`, which collapsed a **known-healthy
  `0`** (the inverter reporting no fault) into `None` whenever the `bms_data` group
  read dropped — `read_all_input_data` still rebuilds the runtime from the surviving
  snapshot, so the BMS code is `None` while the inverter code reads `0`, and
  `0 if 0 else None` is `None`. A `None` code is omitted from the sensor payload, so
  Home Assistant's `Fault Code` sensor went *unknown* on those polls in both HYBRID
  and LOCAL mode. (The integration's earlier carry-forward only covered a full
  link-down where `transport_runtime` is `None`, not this present-but-`None` case.)
  The merge now returns `0` when **either** register was actually read and `None`
  only when **both** are genuinely absent, so a healthy `0` survives a dropped BMS
  read; an active code from either source is still preferred and preserved.
- **A dropped `bms_data` read no longer publishes a degraded battery bank** ([eg4_web_monitor#261](https://github.com/joyfulhouse/eg4_web_monitor/issues/261)):
  the combined (`read_all_input_data`) and chunked (`read_battery`) reads fetch
  register groups as separate Modbus requests. Register 96 (`battery_parallel_count`)
  and all BMS fields live in the `bms_data` group (80-112); battery voltage (reg 4)
  and SOC (reg 5) live in the `power_energy` group (0-31). When only the `bms_data`
  request dropped or returned a short/misrouted frame (common on a flaky WiFi-dongle
  link), reg 96 defaulted to 0 but the valid power-group voltage kept
  `from_modbus_registers` from short-circuiting to `None` — so it built a half-empty
  bank (`battery_count=None`, current/cell/BMS-limit fields all `None`) that
  overwrote the last-good `_transport_battery` cache, flickering battery-bank
  sensors to unavailable. Both reads now track `bms_ok` (false on a failed **or
  short** `bms_data` read) and return `battery=None` in that case, so the callers
  (which both guard `if battery is not None`) preserve the last-good cache. A
  genuine reg 96 = 0 on a successful full read still builds a bank.
- **>4 batteries now accumulate reliably regardless of `battery_parallel_count`** ([eg4_web_monitor#170](https://github.com/joyfulhouse/eg4_web_monitor/issues/170), [eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  inverters expose individual battery data through 4 fixed Modbus input-register
  slots (5002-5121) and rotate >4 physical batteries through them over successive
  reads. The round-robin accumulator keyed on `pos` and trusted Modbus register
  96 (`battery_parallel_count`), which is unreliable on parallel systems (it read
  12 for a 6-battery bank in #170). It only accumulated when reg 96 > 4, wiped the
  whole accumulator on any reg-96 change, and rejected `pos >= reg96`; the parser
  also capped the slot count at reg 96. Any of these dropped a rotated-in battery.
  Accumulation now keys on the **battery serial** (the only identity stable across
  rotation), ignores reg 96 entirely for gating/clearing/counting, and never
  evicts — so a battery latches permanently once it rotates into view. The parser
  derives the slot count from the populated register map, not reg 96. A
  present-but-truncated serial read is skipped for that poll (rather than minting
  a duplicate identity) so partial reads cannot create phantom batteries.

- **Hybrid keeps cloud-only batteries fresh instead of frozen** ([eg4_web_monitor#258](https://github.com/joyfulhouse/eg4_web_monitor/issues/258)):
  some firmware pins <=4 batteries to the 4 Modbus slots and never rotates the
  rest into view (header register 5001, the rotation signal, stays `0`), so with
  a healthy local transport the battery read path only ever refreshes
  `_transport_battery` and the batteries the registers never surface (e.g. a 5th
  on a 5-battery rig) froze at their setup-time cloud `_battery_bank` snapshot —
  present every poll but never updating. `refresh()` now schedules a supplemental
  cloud battery fetch — a mirror of the #222 supplemental-runtime fix — gated to
  fire only when the cloud reports more batteries than the transport surfaces, on
  a dedicated battery-TTL clock (the combined read keeps `_battery_cache_time`
  fresh, so it cannot gate this). Systems whose batteries are fully visible
  locally, and pure-LOCAL installs, make no extra cloud call.

## [0.9.36b13] - 2026-06-15

### Fixed

- **Offline inverter/battery no longer fails model validation** ([eg4_web_monitor#256](https://github.com/joyfulhouse/eg4_web_monitor/issues/256)):
  when a device is offline (`lost: true`) the cloud returns a *partial*
  `getInverterRuntime` / `getBatteryInfo` payload that omits the live/aggregate
  measurement fields. `InverterRuntime` and `BatteryInfo` declared those fields
  required, so `model_validate()` rejected the whole response — discarding even
  the fields that *were* present (statusText, per-string PV, voltages, temps).
  The downstream consumer (eg4_web_monitor) then saw `has_data=False` and made
  **all** of that device's Home Assistant entities unavailable, while a second,
  online inverter in the same station worked normally. The cloud-omittable live
  fields are now `Optional` (`InverterRuntime`: `status`, `ppv`, `soc`, `vBat`,
  `pCharge`, `pDisCharge`, `batPower`, `batteryColor`, `pinv`, `prec`, `peps`;
  `BatteryInfo`: `batStatus`, `soc`, `vBat`, `pCharge`, `pDisCharge`), so a
  partial/offline payload validates and the present fields flow through (an
  offline inverter now reports `statusText="offline"` rather than vanishing).
  `BatteryBank` aggregate properties (`status`, `soc`, `voltage`,
  `charge_power`, `discharge_power`) and the HYBRID HTTP battery fallback are
  `None`-safe so an offline battery doesn't crash `apply_scale(None)`. The
  cloud→transport converters (`InverterRuntimeData.from_http_response`,
  `HTTPTransport.read_battery`) now preserve `None` for the omitted fields
  instead of collapsing them to a phantom `0` reading — so an offline device
  reads "unavailable", not a fake 0 %/0 W/status-0 ("normal"), on the
  transport path too.

## [0.9.36b12] - 2026-06-15

### Added

- **Quick Charge status surfaces the raw holding register 234 value** ([eg4_web_monitor#251](https://github.com/joyfulhouse/eg4_web_monitor/issues/251)):
  `QuickChargeStatus` gains a `quickChargeMinute` field (`int | None`) carrying
  the holding register 234 value in minutes — the writable duration setpoint
  that also counts down as the live remaining minutes while a charge runs.
  `get_quick_charge_detail()` populates it on the local transport path, **idle
  and active**, so a consumer can faithfully mirror the register rather than
  retain a stale preference. It stays `None` on the cloud path (no equivalent
  register). `remainTimeBeforeQuickChargeStop` (seconds, prefers input register
  210) is unchanged. Per LXP-LB reports (@ivanfmartinez).

## [0.9.36b11] - 2026-06-15

### Added

- **Quick Charge remaining time prefers input register 210** ([eg4_web_monitor#251](https://github.com/joyfulhouse/eg4_web_monitor/issues/251)):
  new transport method `read_quick_charge_remaining_seconds()` reads input
  register 210 (the finer-grained seconds countdown exposed by newer firmware,
  ≈v25+) via FC04, non-fatally (returns `None` on a read failure or when the
  register reports 0 on older firmware) and op-lock serialised on the modbus and
  dongle transports. `get_quick_charge_detail()` now prefers register 210 while a
  charge is active and falls back to holding register 234 (minutes × 60) when it
  is unavailable. The cloud path is unchanged (remaining time comes from the
  `getStatusInfo` API value). Holding register 234 (writable minutes setpoint /
  live countdown) and input register 210 (read-only seconds countdown) are
  intentionally kept as distinct registers. Confirmed against an LXP-LB
  (@ivanfmartinez).

## [0.9.36b10] - 2026-06-13

### Fixed

- **Quick Charge local enable starts at firmware default** ([eg4_web_monitor#251](https://github.com/joyfulhouse/eg4_web_monitor/issues/251)):
  on real LXP-LB hardware (thanks @ivanfmartinez) the firmware **rejects writes
  to holding register 234 while quick charge is off**, so pre-writing the
  duration before the enable bit was silently dropped. `enable_quick_charge()`
  now sets only register 233 bit 0 over a local transport — the firmware starts
  the timed charge at its default length and the duration is adjusted live via
  `set_quick_charge_minute()` (register 234 doubles as the live remaining-minutes
  countdown). The `minute` argument is honoured only on the cloud start endpoint;
  HYBRID cloud fallback and the cloud-only path are unchanged.

## [0.9.36b9] - 2026-06-13

### Added

- **Quick Charge over local transport** ([eg4_web_monitor#251](https://github.com/joyfulhouse/eg4_web_monitor/issues/251)):
  `enable_quick_charge`/`disable_quick_charge` are now transport-aware. With a
  local transport (Modbus/Dongle, including HYBRID — which prefers local) they
  write the duration to holding register 234 and toggle the enable bit
  (register 233 bit 0) directly; HYBRID falls back to the cloud endpoint if the
  local write fails, while cloud-only and local-only paths are unchanged. New
  `set_quick_charge_minute()` writes register 234 (the live setpoint, so raising
  it extends a running charge). `get_quick_charge_status`/`get_quick_charge_detail`
  read the status from registers 233/234 in transport mode. Register 234 is now
  mapped (`SNA_HOLD_QUICK_CHARGE_MINUTE`) and register 233 bit 0 is named
  `FUNC_QUICK_CHG_START_EN`; the `quick_charge_minute` feature is detected by
  register presence (EG4_HYBRID/LXP, not just SNA). Confirmed on an 18kPV and an
  LXP-LB.

## [0.9.36b8] - 2026-06-13

### Added

- **Minute-based Quick Charge** ([eg4_web_monitor#251](https://github.com/joyfulhouse/eg4_web_monitor/issues/251)):
  the newer EG4 firmware accepts a fixed-duration quick charge. `start_quick_charge`
  now takes an optional `minute` parameter (sent in the `quickCharge/start` body;
  omitting it preserves legacy "charge until stopped" behaviour, `minute <= 0`
  raises `ValueError`), and `BaseInverter.enable_quick_charge(minute=...)` forwards
  it. `QuickChargeStatus` gained the rich fields the new `getStatusInfo` returns
  (`remainTimeBeforeQuickChargeStop` in seconds, `unclosedQuickChargeTaskId`,
  `unclosedQuickChargeTaskStatus`, `lowVoltProtect`, all with safe defaults for
  older API versions) plus a `remaining_minutes` convenience property (seconds
  rounded up). New `BaseInverter.get_quick_charge_detail()` returns the full
  `QuickChargeStatus` (the existing boolean `get_quick_charge_status()` is
  unchanged for compatibility). Reverse-engineered live on an 18kPV via cloud,
  2026-06-13.

### Fixed

- **System Charge SOC Limit register metadata now allows 101** (consistency
  follow-up to [eg4_web_monitor#158](https://github.com/joyfulhouse/eg4_web_monitor/issues/158)):
  reg 227 (`HOLD_SYSTEM_CHARGE_SOC_LIMIT`) `max_value` was a stale 100 while the
  read property, the cloud setter (`set_system_charge_soc_limit`, documented for
  top balancing), and the HA entity already used 101. Aligned the metadata (and
  the parameter-reference docs) to 0-101, where 101 = LiFePO4 top balancing.
  Cloud-confirmed accepting 101 on an 18kPV (reg 227 write 80 → 101 → restore,
  2026-06-13). No behaviour change — `max_value` is documentary; this removes
  the last inconsistency.

## [0.9.36b7] - 2026-06-13

### Fixed

- **AC Charge SOC Limit now allows 101%** ([eg4_web_monitor#158](https://github.com/joyfulhouse/eg4_web_monitor/issues/158)):
  the inverter accepts **101%** as a "never stop AC charging" setting (the stop
  threshold is unreachable since SOC cannot exceed 100), used for battery cell
  balancing — but reg 67 was capped at 100 in every path, so a live-101 value
  read back as out-of-range (`None`) and writes of 101 raised `ValueError`. The
  101 ceiling is now allowed across all of them: the `ac_charge_soc_limit` read
  property (the library-level cause of the live-101 read-back as `None`), reg 67
  (`HOLD_AC_CHARGE_SOC_LIMIT`) `max_value` metadata, and every write path —
  `BaseInverter.set_ac_charge_soc_limit()`, `HybridInverter.set_ac_charge(soc_limit=…)`,
  and the `set_ac_charge_soc_limits(end_soc=…)` pair on both `HybridInverter`
  and the cloud `ControlEndpoint`. The AC charge *power* bound and the start-SOC
  bound (0–90) are unchanged, as are all other SOC limits. Matches the existing
  101 cap already used for the System Charge SOC Limit. Reported by @DoubleDoc on
  an 18kPV.

## [0.9.36b6] - 2026-06-12

### Added

- **`FUNC_PV_SELL_TO_GRID_EN` pinned to holding register 179 bit 3 and wired
  for local Modbus** ("Export PV Only" in the EG4 web UI, GH
  [eg4_web_monitor#135](https://github.com/joyfulhouse/eg4_web_monitor/issues/135)):
  pinned 2026-06-12 ~16:05–16:07 PT via authorized live cloud
  functionControl toggles with raw verification through `remoteRead`
  (179, 1) valueFrame (base64, little-endian uint16) on BOTH 12K-hybrid
  models — FlexBOSS21 52******81 (`disable_pv_sell_to_grid` toggled raw
  `0x104c` → `0x1044`, XOR `0x0008` = single bit 3, named param True→False
  in lockstep; re-enable restored `0x104c`, verified) and 18kPV 45******18
  (same toggle, same `0x104c` → `0x1044` → restored `0x104c`, verified).
  Register-level evidence equivalent to a local before/after probe, proven
  directly on both family models — no extrapolation needed. The
  `FUNC_179_BIT3` placeholder in `REGISTER_TO_PARAM_KEYS[179]`
  is replaced by the real name, so local/dongle parameter decode now surfaces
  the bit and `write_named_parameters({"FUNC_PV_SELL_TO_GRID_EN": ...})`
  performs the read-modify-write locally. `HybridInverter` gains dual-path
  `enable_pv_sell_to_grid` / `disable_pv_sell_to_grid` /
  `get_pv_sell_to_grid_status` / `set_pv_sell_to_grid` overrides (transport
  RMW on reg 179 bit 3, atomic cloud function-control without a transport —
  the same pattern as the battery charge/discharge control bits 9/10), plus
  the `FUNC_EXT_BIT_PV_SELL_TO_GRID = 3` constant. The canonical holding
  table's spec name for the same bit (`FUNC_BAT_WAKEUP_EN`, "Battery wakeup /
  PV sell first enable") corroborates the pin and is cross-referenced.

### Fixed

- **EG4_OFFGRID register-110 layout corrected: Battery ECO is bit 15, buzzer is bit 7**
  (adjudication of eg4_web_monitor [PR #220](https://github.com/joyfulhouse/eg4_web_monitor/pull/220)
  / [#197](https://github.com/joyfulhouse/eg4_web_monitor/issues/197) follow-up):
  the shared `REGISTER_TO_PARAM_KEYS[110]` table is 18kPV-derived; on the SNA
  platform (12000XP/6000XP) live hardware evidence shows `FUNC_BATTERY_ECO_EN`
  toggling raw bit 15 (`0x0080`↔`0x8080`, bidirectional write test) while the
  bit-9 named write returns success without changing the inverter, and the
  stock SNA cloud decode places the buzzer at bit 7 (sole set flag with raw
  `0x0080`), matching the ant0nkr lxp_modbus reference. Local Modbus/dongle
  transports now resolve register 110 through a family-specific layout
  (`OFFGRID_REGISTER_110_PARAM_KEYS`) for `EG4_OFFGRID`: ECO=15, buzzer=7,
  displaced/unverified slots as `FUNC_110_BITn` placeholders. `FUNC_GREEN_EN`
  intentionally keeps the 18kPV bit-8 position pending an SNA toggle test
  (lxp_modbus suggests bit 14). All other families are byte-for-byte
  unchanged; cloud writes were always correct (server-side bit mapping).

### Changed

- **`grid_peak_shaving` family default for EG4_OFFGRID is now `False`**
  (same adjudication): GRID peak shaving requires grid-parallel
  import/export blending, which the no-sellback SNA platform does not do —
  it uses `FUNC_GEN_PEAK_SHAVING` (generator overload protection) instead.
  Field data: stock SNA12K-US cloud dump reads `FUNC_GEN_PEAK_SHAVING=True`
  / `FUNC_GRID_PEAK_SHAVING=False` and exposes no
  `_12K_HOLD_GRID_PEAK_SHAVING_POWER` parameter, so the register probe
  cannot re-enable the flag on this family either. The old `True` dated to
  the v0.4.0 feature-table bulk fill, not hardware evidence. Generator
  input-register definitions 124/125 (Egen) gained documentation caveats
  recording why PR #220's raw-Wh AC-couple-energy reinterpretation was
  rejected (the reporter's own sweep shows bit-field behavior, not energy).

## [0.9.36b5] - 2026-06-12

### Fixed

- **Off-grid `consumption_power` falls back to the cloud load split**
  ([eg4_web_monitor#226](https://github.com/joyfulhouse/eg4_web_monitor/issues/226)
  residual): the cloud does not populate `consumptionPower` for the EG4
  Off-Grid family (it reads a false 0 under load), so with no transport
  data the property returned a useless value and the integration's Loads
  sensor went unknown during hybrid link-down windows. The HTTP branch is
  now family-aware: for EG4_OFFGRID it returns
  `epsLoadPower + smartLoadPower + gridLoadPower` (the authoritative
  split, live-confirmed on a 6000XP). The transport energy-balance path
  and all other families are unchanged.

## [0.9.36b4] - 2026-06-12

### Added

- **Forced discharge controls** (regs 82/83,
  [eg4_web_monitor#207](https://github.com/joyfulhouse/eg4_web_monitor/issues/207),
  co-authored with DevTodd): `set_forced_discharge_power(power_kw)` (cloud
  float kW, 0–25.5) and `set_forced_discharge_soc_limit(percent)` setters
  plus the matching properties. **Register 82 stores 100 W units (kW
  scale), not percent** — hardware set-2.5kW-read-raw-25 verification and
  the cloud maintain page (float field, [0, 25.5] = the raw uint8 ceiling)
  falsified the 18KPV PDF's percent claim; the canonical table and scaling
  map are corrected accordingly. Live-verified by cloud
  write/readback/revert on an 18kPV and a FlexBOSS21.
- **Register 202 located and documented** (`_12K_HOLD_STOP_DISCHG_VOLT`,
  Stop Discharge Voltage, 40–56 V, raw decivolts — confirmed by
  single-register cloud window reads plus a raw read of 400 against the
  cloud's 40 V): canonical row added; the `REGISTER_TO_PARAM_KEYS` entry
  is deliberately deferred to the release that ships the entity.
- **Device type code 38 mapped to the EG4 6000XP (EG4_OFFGRID)**
  ([eg4_web_monitor#222](https://github.com/joyfulhouse/eg4_web_monitor/issues/222)):
  feature detection, transport discovery, model naming, and the network
  scanner all resolve code 38 directly instead of falling back to
  model-name heuristics (field-reported by two 6000XP systems).
- **Cloud smart-load split exposed for the EG4 Off-Grid family**:
  `smart_load_power` / `grid_load_power` properties surface the cloud-only
  `smartLoadPower`/`gridLoadPower` runtime fields (the GEN-as-smart-load
  port draw; `peps` is the combined backup output). In hybrid mode these
  fields ride a supplemental HTTP runtime refresh on the normal runtime
  TTL — gated to EG4_OFFGRID with a healthy link and cloud credentials —
  so they keep updating instead of freezing at the setup-time snapshot.
  No Modbus register source is known; pure-local operation does not carry
  these fields.

### Fixed

- **WiFi dongle transport reconnects after silent path loss**
  ([eg4_web_monitor#226](https://github.com/joyfulhouse/eg4_web_monitor/issues/226)):
  a response timeout never tore down the TCP connection, so after a silent
  path drop (VPN tunnel break, NAT/conntrack flush — no RST/FIN delivered)
  every poll re-used the same dead ESTABLISHED flow forever and only an
  integration reload could recover. Every response timeout and EOF now
  tears the connection down; the next request (or link-down probe) dials a
  fresh TCP connection, so polling self-restores within a poll cycle of the
  path returning. The 0.9.36b3 reconnect gate covered pymodbus transports
  only; this closes the same gap for the raw-TCP dongle transport.
- **Dongle connection state can no longer be corrupted by partial
  connects**: `_connected` is set only after the socket is fully usable
  (open AND initial-data window handled); every connect failure path tears
  down, and a dongle that accepts then immediately closes (single-client
  slot conflict) now fails the attempt into the retry/backoff cycle instead
  of being declared connected.
- **Concurrent dongle connects serialized**: `connect()` now holds a
  dedicated lock and the loser of a connect race returns the winner's
  fresh connection — two parallel dials can no longer fight over the
  dongle's single TCP slot. Request-path reconnection happens only under
  the per-transaction lock.
- **Write requests never resend the same packet on ACK loss** (codex
  review): after a timeout, EOF, or socket error during a write, the
  pre-built packet is not retransmitted in-call (the inverter may have
  already applied it — a resend could replay stale bit-field values over a
  concurrent writer's change). All write failures propagate to
  `write_named_parameters`' sequence-level retry, which re-reads the
  register before re-writing.
- **Parallel-group history: `eImportDay`/`eGenDay` parsed from
  monthColumn** (live-found during the 3.4.0-beta.4 verification): the
  parallel endpoint names grid import `eImportDay` (not `eToUserDay`), so
  the `grid_import` history series came back empty; generator energy is
  now exposed as `generator_kwh` alongside it. Re-running a historical
  import after upgrading backfills the affected series (idempotent).

## [0.9.36b3] - 2026-06-11

Backfilled summary — see the
[GitHub release notes](https://github.com/joyfulhouse/pylxpweb/releases/tag/v0.9.36b3)
for full detail.

### Added

- **Transport link health**: after 3 consecutive failed local reads the
  link is declared down — stale transport data stops being served, the
  dead link is probed every cycle (rate-limited), and everything
  self-restores on reconnection.
- **Typed monthly daily-energy history API** (`inverterChart`
  monthColumn) powering the integration's `import_historical_data`
  service.
- **Energy value sanity checks**: physical-bounds validation with
  always-on monotonicity, self-heal ceilings in both directions, and an
  absolute daily cap on warm-up/seed reads.

### Fixed

- **Modbus write/read paths widened to `ModbusException`** so
  `ConnectionException` reaches the reconnect gate (previously only
  `ModbusIOException` counted and a dropped TCP session wedged the
  pymodbus transport).
- **Register-semantics cluster**: `output_power` load semantics, net
  `grid_power` flow, canonical yield pairing, and battery cell-number
  registers uncrossed (offset 14 = temp, 15 = voltage).

## [0.9.36b2] - 2026-06-10

### Fixed

- **WiFi dongle parameter writes survive TCP connection drops without write
  wars** ([eg4_web_monitor#201](https://github.com/joyfulhouse/eg4_web_monitor/issues/201)):
  the dongle drops its TCP link mid-sequence during parameter writes (firmware
  timeout / cloud-connection priority), which previously failed the whole write
  in LOCAL-only mode. `write_named_parameters` now retries the ENTIRE
  read-modify-write sequence on transport errors — tearing down the dead
  connection and RE-READING the register before re-writing, so a retry can
  never replay stale bit-field values over a concurrent writer's change.
  Request-level timeout resends were removed from the write path for the same
  reason, and post-write verification mismatches are now diagnostic-only
  (warn + accept) instead of triggering a re-write.
- **Write ACK echo validation** — misrouted dongle responses for the SAME
  register can no longer confirm a write they don't belong to: FC06 ACKs must
  echo the written value and FC16 ACKs the register count.
  `_parse_response()` now parses the real 16-byte write-ACK layout
  (action + func + serial + register + payload, no byte_count header);
  read-style ACK echoes still fall through to the read parser, so a
  legitimate ACK can never false-positive into a write error.
- **All multi-request reads serialized on the dongle's single TCP link**:
  `read_runtime`, `read_energy`, `read_battery`, `read_all_input_data`,
  `read_parameters`, `read_midbox_runtime`, and the device-info reads now hold
  the operation lock, so a coordinator poll can no longer interleave with a
  write retry/reconnect and misroute responses.
- **Cloud battery bank full/remaining capacity double-counted banks whose
  master module mirrors pack totals** (eg4_web_monitor live finding): the
  cloud's `fullCapacity`/`remainCapacity` aggregates sum the module array, and
  on banks where module 01 reports PACK-level values the sum double-counts
  (live 18kPV 3x280 Ah: 840+280+280 -> 1400 Ah "full", 487+162+173 -> 822 Ah
  "remaining" vs true 840/495.6). `BatteryBank.full_capacity` /
  `remain_capacity` now prefer the BMS-reported bank pair
  (`maxBatteryCharge`/`currentBatteryCharge`), switching sources TOGETHER on a
  single complete-pair gate: open-loop systems (lead-acid / no BMS comms,
  pair reads 0/None) and half-present pairs keep the legacy fields for BOTH
  properties, so the displayed pair can never mix sources.

## [0.9.36b1] - 2026-06-08

### Added

- **`BatteryControlMode` enum** (`SOC` / `VOLTAGE`) exported from the package root,
  with `from_voltage_flag()` and `is_voltage` helpers. Models the register-179
  charge/discharge regime (bit 9 charge, bit 10 discharge; 0 = SOC, 1 = Voltage).
- **Friendly battery-control helpers** on `HybridInverter`:
  `get/set_battery_charge_control_mode`, `get/set_battery_discharge_control_mode`
  (enum-based), and `get_active_charge_limit()` / `get_active_discharge_cutoff()`
  which return whichever limit (SOC % or Voltage) the live regime is honoring.
- **Register 228** (`HOLD_SYSTEM_CHARGE_VOLT_LIMIT`, DIV_10) added to the holding
  register map.

### Fixed

- **Battery-control methods now work over the cloud (HTTP), not just local
  transport.** The shared bit/value helpers (`_read_modbus_register`,
  `_write_modbus_register`, `_get_register_bit`, `_set_modbus_register_bit`) are
  now dual-path: transport mode does an on-device read-modify-write; cloud mode
  uses the atomic `control_function` API for bits and `read_parameters` /
  `write_parameters` for values. This fixes `get/set_battery_charge_control`,
  `get/set_battery_discharge_control`, the voltage/SOC limit getters/setters,
  current limits, charge-last, and start-discharge-power in cloud and hybrid mode.
- **Cloud bit writes no longer corrupt sibling bits.** `set_eps_enabled`,
  `set_forced_charge`, `set_forced_discharge`, and `set_sporadic_charge` previously
  used a read-modify-write that read `reg_<n>` (a key the cloud API never returns),
  zeroing the base value and clearing unrelated bits in register 21/233 in cloud
  mode. They now route through the atomic `control_function` path.
- **Cloud voltage reads reconstruct the raw register value** using each register's
  scale, so callers that re-apply the scale get the same result as the transport
  path, and float-like cloud strings (e.g. `"59.5"`) no longer raise.
- **Register 169 cloud name** corrected to `HOLD_ON_GRID_EOD_VOLTAGE` (matches the
  EG4 cloud API and the existing integer constant; a non-canonical spelling made
  the on-grid EOD voltage unreadable in cloud mode). Confirmed via live cloud read.

## [0.9.35] - 2026-06-05

### Fixed

- **PV/forced charge power register (reg 74) addressable locally** — added
  `74: ["HOLD_FORCED_CHG_POWER_CMD"]` to `REGISTER_TO_PARAM_KEYS` so the local
  Modbus path can read/write the forced/PV charge power command by name. It was
  missing from the local map, which forced consumers onto the wrong register 64
  (a 0-100% charge-power limit) with a lossy kW↔% conversion.
- **Reg 74 unit metadata corrected** — `HOLD_FORCED_CHG_POWER_CMD` is **100W
  units** (0-150 = 0-15 kW, same encoding as AC charge power reg 66), not a
  percentage. Fixed the register comment, the `HoldingRegisterDefinition`
  (`unit`/`max_value`/description), the scaling note, and the
  `HybridInverter.set_forced_charge_power()` / `get_charge_discharge_power()`
  docstrings; `set_forced_charge_power` now accepts 0-150 (was capped at 100).
  Hardware-verified: FlexBOSS reg74=20→2.0 kW, 18kPV reg74=120→12.0 kW.
- **Packaging** — moved `classifiers` back under `[project]` (it was misplaced
  under `[project.urls]`, breaking `uv build`) and dropped the deprecated
  License classifier in favor of the SPDX `license` field.

## [0.9.32] - 2026-05-31

### Added

- **BMS permission/request flags (reg 95 bitmap)** — input register 95 is now decoded as a
  BMS permission/request bitmap (eg4 issue #232), confirmed against the cloud API booleans
  `bmsCharge` / `bmsDischarge` / `bmsForceCharge`:
  - `decode_bms_permissions(raw)` helper + `BMS_PERMISSION_ALLOW_CHARGE` (0x01),
    `BMS_PERMISSION_ALLOW_DISCHARGE` (0x02), `BMS_PERMISSION_FORCE_CHARGE` (0x20) constants.
  - `InverterRuntimeData.bms_allow_charge` / `bms_allow_discharge` / `bms_force_charge` (decoded
    from reg 95 in `from_modbus_registers`).
  - Dual-source `BaseInverter.bms_allow_charge` / `bms_allow_discharge` / `bms_force_charge`
    properties (transport reg-95 decode, falling back to the cloud `RuntimeInfo` booleans).
  - `BatteryBankData.allow_charge` / `allow_discharge` / `force_charge` (LOCAL) and matching
    `BatteryBank` properties (CLOUD, delegating to the parent inverter) so the flags surface in
    every connection mode.
  - The legacy reg-95 `battery_status_inv` enum is retained (read-but-unsurfaced); its register
    description now documents the bitmap interpretation.

## [0.9.29] - 2026-05-30

### Added

- **Typed consumed-surface public API** (typed seam contract): export the device hierarchy
  (`BaseInverter`, `Battery`, `BatteryBank`, `MIDDevice`, `ParallelGroup`, `Station`), transport
  data classes (`InverterRuntimeData`, `InverterEnergyData`, `BatteryData`, `BatteryBankData`,
  `MidboxRuntimeData`), and feature types (`InverterFeatures`, `InverterModelInfo`,
  `InverterFamily`, `GridType`) from the package root so consumers import a stable, typed surface.
- **Public transport accessors** on `BaseInverter` and `MIDDevice`: `transport`, `transport_runtime`,
  `transport_energy`, `transport_battery` (read-only) — replacing private `_transport*` poking by
  consumers.
- **`BaseInverter.set_cache_ttls(*, runtime=, energy=, battery=)`**: public API to pin transport-data
  cache TTLs to a consumer's polling interval (replaces writing private `_*_cache_ttl` attributes).
- **`BaseInverter.has_runtime_data`** and **`BaseInverter.power_rating_text`** properties, and
  **`BatteryBank.cycle_count`** property — close device-object seam gaps so the consumed property
  surface resolves real values instead of None.

## [0.9.26] - 2026-03-04

### Added

- **Battery protocol framework**: Complete battery protocol system for direct RS485 battery
  communication, including base classes, EG4 master protocol (firmware-derived register map),
  EG4 slave protocol (standard EG4-LL register map), auto-detection, and BatteryModbusTransport
  for direct RS485 battery reading
- **Battery register collection script**: Utility for capturing raw battery register data

### Fixed

- **Split-phase EPS power fallback**: When combined EPS power/apparent power registers read 0W
  (firmware gap on split-phase inverters), `from_modbus_registers(split_phase=True)` now computes
  combined values from L1+L2 per-leg registers
- **eps_apparent_power field mapping**: Corrected legacy `eps_status` field name to
  `eps_apparent_power` in transport field mappings
- **BatteryModbusTransport context manager**: Added missing async context manager and removed
  duplicate Modbus read

### Changed

- **BatteryProtocol as ABC**: Battery protocols now use abstract base class with immutable
  `register_blocks` property
- **Shared battery protocol utilities**: Consolidated duplicated protocol utilities into base module

## [0.9.17] - 2026-02-26

### Added

- **Battery round-robin accumulator** ([#170](https://github.com/joyfulhouse/pylxpweb/issues/170)): Systems with >4 batteries expose 4 register slots that rotate across refresh cycles. The accumulator merges slot data using the `pos` field (register offset 24, high byte) as canonical battery identity, building a complete virtual register map over `ceil(battery_count/4)` polls. All batteries populate and downstream `BatteryBankData` sees the full bank.
- **`BatteryData.last_seen` timestamp**: Per-battery staleness tracking — records when each battery's registers were last physically read from the inverter. Non-accumulated reads (≤4 batteries) stamp `datetime.now()` on all batteries.
- **Cloud API response collection**: `pylxpweb-collect` gains `--no-api` flag (default: on) that fetches raw JSON from `getBatteryInfo`, `getInverterRuntime`, `getInverterEnergy`, and `getMidboxRuntime` alongside the existing register scan — enables cloud-vs-local data comparison.

### Fixed

- **GridBOSS CT ghost voltage** ([#162](https://github.com/joyfulhouse/eg4_web_monitor/issues/162)): Raised MID grid voltage canary floor from 0V to 5V. Disconnected grid/gen CT inputs produce ~0.5-1.5V leakage from electromagnetic coupling, which is physically normal but was being rejected as corruption.

## [0.9.0] - 2026-02-10

### Changed

- **Canonical register migration**: Replaced legacy `register_maps.py` (~1395 lines) with typed `RegisterDefinition` system in `registers/` module. All `from_modbus_registers()` methods now consume canonical definitions directly via `_canonical_reader.py` (read_raw/read_scaled) and `_field_mappings.py` dictionaries.
- **RegisterDataMixin extraction**: Consolidated duplicated register read/decode logic from `_modbus_base.py` and `dongle.py` into shared `_register_data.py` mixin, reducing transport code by ~500 lines.
- **HA boundary bleed cleanup**: Removed Home Assistant-specific concepts from pylxpweb device layer, ensuring clean library boundaries.
- **MIDDevice dual-source properties**: All GridBOSS runtime properties now support both Modbus register data and HTTP API data via `MidboxRuntimeData` as single data source. Properties fall through from transport runtime to HTTP data when register values are None.

### Fixed

- **Smart port status register**: Smart port status is in **holding register 20** (bit-packed, 2 bits per port), not input registers 105-108 (those are AC couple energy high words). `read_midbox_runtime()` now reads holding reg 20 in addition to input register groups.
- **`from_http_response()` voltage scaling**: Fixed missing `/10` division for decivolts in HTTP-sourced voltage values.

### Removed

- `register_maps.py` (~1395 lines) — replaced by canonical register system
- `_scaled()` method on MIDDevice (69 call sites migrated to `_raw_float()`)
- Dead imports: `scale_mid_voltage`, `scale_mid_current`, `scale_mid_frequency`, `_scale_energy`, `Callable`

## [0.8.7] - 2026-02-07

### Changed

- **Rate limiter**: Replaced hourly counter with sliding window algorithm, changed rate unit to req/hr

## [0.8.6] - 2026-02-06

### Fixed

- **Windows compatibility**: Renamed files containing asterisk characters for Windows filesystem compatibility

## [0.8.5] - 2026-02-05

### Added

- **3-phase RMS current**: Added RMS current support for LXP three-phase inverters

## [0.8.4] - 2026-02-05

### Fixed

- **FlexBOSS18 model detection**: Corrected powerRating mapping - FB18 uses powerRating=9, not 6. This fixes misidentification of FlexBOSS18 as FlexBOSS21 in local mode. (joyfulhouse/eg4_web_monitor#133)

### Added

- Sample data: FlexBOSS18, GridBOSS

## [0.8.3] - 2026-02-05

### Added

- **LXP-LB series support**: US and non-US regional detection for LuxPower LB models
- **12KPV/18KPV/FlexBOSS model differentiation**: Better model identification based on power ratings
- **Brazil COUNTRY_MAP entry**: Support for Brazilian accounts in API responses

### Fixed

- **Installer account plant listing**: Use correct endpoint for installer accounts
- **Inverters without batteries**: Support devices that have no battery bank attached

### Changed

- Linting improvements and removal of unused type ignores

## [0.8.0] - 2026-02-04

### Changed

- **BREAKING: Inverter family rename** - Family names updated for clarity:
  - `SNA` → `EG4_OFFGRID` (12000XP, 6000XP - off-grid, no grid sellback)
  - `PV_SERIES` → `EG4_HYBRID` (18kPV, 12kPV, FlexBOSS - grid-tied hybrid)
  - `LXP_EU` → `LXP` (merged with LXP_LV - all Luxpower use same registers)
  - `LXP_LV` → `LXP` (merged - identical register maps)
  - Old names remain as deprecated aliases for backwards compatibility

### Added

- **Deprecation warnings** for legacy family names via `resolve_family()` helper
- **LXP-LB-BR 10kW support** - Brazil model (device type code 44) now recognized
- `resolve_family()` function for migrating legacy family names with warnings

### Deprecated

- `InverterFamily.SNA` - use `InverterFamily.EG4_OFFGRID` instead
- `InverterFamily.PV_SERIES` - use `InverterFamily.EG4_HYBRID` instead
- `InverterFamily.LXP_EU` - use `InverterFamily.LXP` instead
- `InverterFamily.LXP_LV` - use `InverterFamily.LXP` instead

### Fixed

- Discovery API `get_model_family_name()` returns new family names
- Documentation updated throughout to use new naming convention

## [0.6.7] - 2026-01-31

### Added

- **Modbus RTU serial transport**: New `ModbusSerialTransport` for direct communication via USB-to-RS485 adapters using Modbus RTU protocol
- `create_serial_transport()` factory function for easy serial transport creation
- `TransportType.MODBUS_SERIAL` enum value with full config validation (port, baudrate, parity, stopbits)
- Serial-specific `TransportConfig` fields (`serial_port`, `serial_baudrate`, `serial_parity`, `serial_stopbits`)

### Fixed

- **GridBOSS smart port status registers**: Restored INPUT registers 105-108 for smart port status, fixed MID register comments
- **GridBOSS double-scaling**: Resolved double-scaling for voltage, current, and frequency sensors
- **GridBOSS energy registers**: Enabled energy registers for local transport
- **MIDDevice None handling**: Handle None values in transport-to-runtime conversion
- **Smart port register conflicts**: Removed conflicting smart port status registers from GridBOSS Modbus map

## [0.6.6] - 2026-01-30

### Added

- **Network scanner module**: Device autodiscovery for finding inverters on the local network

### Fixed

- Code review issues in network scanner

## [0.6.5] - 2026-01-30

### Fixed

- **GridBOSS voltage scaling**: All 9 voltage registers in `GRIDBOSS_RUNTIME_MAP` corrected from `SCALE_NONE` to `SCALE_10` — raw values are volts × 10, not direct volts (validated against web API)
- **GridBOSS hybrid power formula**: `computed_hybrid_power` changed from `load_power - smart_load_total_power` to `ups_power - grid_power` to match web API computation (validated: exact match)
- **Battery bank capacity**: `max_capacity` and `current_capacity` now populated from Modbus register 97 (`battery_capacity_ah`) in `BatteryBankData.from_modbus_registers()` — works across all inverter families (PV_SERIES, LXP_EU, SNA)
- **Modbus TID desync recovery**: Added `_sync_transaction_ids()` on connect to drain stale gateway responses after reconnect/reconfigure, preventing cascading transaction ID mismatch errors
- **Modbus energy read resilience**: BMS registers (80-112) now read separately with graceful fallback if unavailable, preventing entire energy read from failing on some firmware versions

## [0.6.3] - 2026-01-27

### Fixed

- **Local Transport Parameter Bug**: Fixed parameters showing as all-false/zero for LOCAL mode (Modbus/Dongle) devices
  - Root cause: `_fetch_parameters()` was using `read_parameters()` which returns raw register addresses as keys (`reg_21`, `reg_110`)
  - Switch entities expect named parameter keys like `FUNC_EPS_EN`, `FUNC_GREEN_EN`
  - Fixed by using `read_named_parameters()` which decodes bit fields and returns proper parameter names
  - This affects all LOCAL mode devices including FlexBOSS21, 18kPV, SNA, LXP-EU
  - Now parameters like `FUNC_EPS_EN`, `FUNC_AC_CHARGE`, `FUNC_GREEN_EN` work correctly

### Changed

- Expanded register group for Battery/SOC config from 20 registers to 30 to ensure register 110 (FUNC_GREEN_EN) is included

## [0.5.42] - 2026-01-27

### Changed

- **Unified Register Mappings**: Removed `_18KPV` suffix from mapping constants since register mappings are identical across all device families (18kPV, FlexBOSS21, SNA, LXP-EU)
  - `REGISTER_TO_PARAM_KEYS_18KPV` → `REGISTER_TO_PARAM_KEYS`
  - `PARAM_KEY_TO_REGISTER_18KPV` → `PARAM_KEY_TO_REGISTER`
  - `REGISTER_STATS_18KPV` → `REGISTER_STATS`
  - Device-specific naming differences (e.g., `HOLD_COM_ADDR` vs `HOLD_MODBUS_ADDRESS`) handled by alias system

### Fixed

- **Register Mapping Corrections** (validated against live hardware):
  - Register 21: Fixed overflow - reduced from 27 to 16 bit fields (max for 16-bit register)
  - Register 22: Corrected to FUNC_LSP_* bit fields (not HOLD_START_PV_VOLT)
  - Register 26: Removed invalid mixed HOLD value, retained bit fields only
  - Register 110: Swapped bits 5/6 (FUNC_BUZZER_EN/FUNC_TAKE_LOAD_TOGETHER)
  - Register 19: Changed from mixed bit field to single `HOLD_DEVICE_TYPE_CODE`

- **Bit Field Write Safety**: Changed from warning to `ValueError` when bit field mapping is inconsistent - prevents accidental writes to wrong registers

## [0.5.41] - 2026-01-27

### Changed

- **Code Simplification**: Extract shared register reading logic to `_register_readers` module
  - Consolidates duplicated code between `ModbusTransport` and `DongleTransport`
  - Shared functions: `is_midbox_device`, `read_device_type_async`, `read_serial_number_async`, `read_firmware_version_async`, `read_parallel_config_async`
  - Reduces codebase by ~190 lines while maintaining full backward compatibility

## [0.5.40] - 2026-01-26

### Added

- **Parallel Group Detection via Register 113** - Device discovery now uses input register 113 for accurate parallel group detection:
  - Packed format: bits 0-1 = master/slave role, bits 2-3 = phase, bits 8-15 = group number
  - New `read_parallel_config()` method in `ModbusTransport` and `DongleTransport`
  - `DeviceDiscoveryInfo` now includes `parallel_master_slave` field (0=standalone, 1=master, 2=slave, 3=3-phase master)
  - New properties: `parallel_role_name`, `parallel_phase_name`, `is_master`
  - Holding registers 107-108 used as fallback (less reliable on some firmware)

### Changed

- `discover_device_info()` now prefers input register 113 over holding registers 107-108 for parallel detection
- `is_standalone` property now checks both `parallel_number` and `parallel_master_slave` fields

## [0.5.39] - 2026-01-26

### Added

- **Individual Battery Data Parity** - Full support for individual battery modules via local Modbus (#83):
  - Read all 3 batteries from extended registers (5002+, 30 registers per battery)
  - All operational data matches web API: voltage, current, SOC, SOH, temperatures, cell voltages
  - New `BatteryData` fields: `min_cell_temperature`, `max_cell_temperature`
  - Properly scaled charge/discharge current limits (deciamps)

### Fixed

- **BMS Cell Voltage Scaling** - Fixed aggregate BMS cell voltages in runtime data (#83):
  - Changed `bms_max_cell_voltage` and `bms_min_cell_voltage` from `SCALE_NONE` to `SCALE_1000`
  - Registers 101-102 contain millivolts, now correctly converted to volts
  - Applies to both PV_SERIES and LXP_EU register maps

- **Individual Battery Scaling Issues** - Fixed multiple scaling problems in individual battery data:
  - Cell voltage: Removed redundant `/1000.0` division (scaling now handled in register map)
  - Current: Changed from `SCALE_100` to `SCALE_10` (value is in deciamps, not centiamps)
  - Charge/discharge current limits: Changed from `SCALE_100` to `SCALE_10`

## [0.5.38] - 2026-01-26

### Added

- **GridBOSS Full Parity with Web API** - Complete data support for MID/GridBOSS devices via local Modbus:
  - Energy today registers: load, UPS, to-grid, to-user, AC couple, smart load (L1/L2)
  - Energy total registers: lifetime accumulated values for all energy categories
  - Smart port status registers (105-108): port mode detection (off/smart_load/ac_couple)
  - Extended `read_midbox_runtime()` to read registers 0-108 and 128-131
  - New computed properties: `smart_load_total_power`, `computed_hybrid_power`

### Fixed

- **Smart Port Status Registers** - Found correct location at registers 105-108 (not 81-84 which are energy totals)
- **AC Couple Energy Register** - Fixed register address for `ac_couple_1_energy_today_l1` (60, not 50)
- **Smart Load Energy Registers** - Fixed register addresses for `smart_load_1_energy_today_l1/l2` (62-63)
- **Hybrid Power Calculation** - Added `computed_hybrid_power` property that calculates from `load_power - smart_load_total_power` when direct register value is unavailable

### Documentation

- Added note that `hybrid_power` is a calculated value on the web API, approximated locally from load and smart load power

## [0.5.12] - 2026-01-23

### Added

- **Model-Specific Modbus Register Maps** - Support for different inverter families with varying register layouts (#103):
  - `RegisterField` dataclass for defining individual register fields with address, bit width, scaling, and signed support
  - `RuntimeRegisterMap` and `EnergyRegisterMap` dataclasses for complete register definitions
  - `PV_SERIES_RUNTIME_MAP` and `PV_SERIES_ENERGY_MAP` for EG4-18KPV (32-bit power values)
  - `LXP_EU_RUNTIME_MAP` and `LXP_EU_ENERGY_MAP` for LXP-EU 12K (16-bit power values, 4-register offset)
  - `get_runtime_map()` and `get_energy_map()` factory functions for family-based map selection
  - `inverter_family` parameter added to `ModbusTransport` and `create_modbus_transport()`

### Fixed

- **Modbus Timeout Handling** - Removed `asyncio.wait_for()` wrapper from Modbus reads (#103):
  - Pymodbus handles timeouts internally; double-timeout caused transaction ID desynchronization
  - Now properly catches `ModbusIOException` for timeout detection
  - Added single-client limitation documentation (Modbus TCP supports only one concurrent connection)

- **Register Collision Fix** - Per-PV string energy fields set to `None` (#103):
  - Registers 91-102 are BMS data, not per-PV string energy
  - Per-PV string energy counters are not available via Modbus (only aggregate energy)
  - Per-PV string power (registers 6-11) remains available in runtime data

### Removed

- **Flaky Integration Test** - Removed `test_concurrent_refresh_efficiency` (#103):
  - Test had timing-dependent assertions that failed under caching conditions

## [0.5.3] - 2026-01-08

### Fixed

- **Modbus BMS Register Mappings** - Corrected register definitions per Yippy's documentation (#97):
  - Register 5 now properly unpacks SOC (low byte) and SOH (high byte) as packed value
  - Inverter fault/warning codes at registers 60-63 (32-bit values)
  - BMS fault/warning codes at registers 99-100
  - Added BMS data registers 80-112 for cell voltage, temperature, and cycle count

### Added

- **BMS Cell Data in BatteryBankData** - New fields from Modbus BMS registers:
  - `max_cell_voltage`, `min_cell_voltage` (V, from registers 101-102)
  - `max_cell_temperature`, `min_cell_temperature` (°C, from registers 103-104)
  - `cycle_count` (from register 106)

### Changed

- **Register Constants** - Renamed INPUT_* constants for clarity:
  - `INPUT_SOC` + `INPUT_SOH` → `INPUT_SOC_SOH` (packed register 5)
  - `INPUT_BMS_FAULT` → `INPUT_BMS_FAULT_CODE` (register 99)
  - `INPUT_BMS_WARNING` → `INPUT_BMS_WARNING_CODE` (register 100)
  - Added `INPUT_BMS_*` constants for all BMS passthrough registers

## [0.5.0] - 2026-01-06

### Added

- **Transport Abstraction Layer** - New pluggable transport system for local and cloud communication:
  - `BaseTransport` - Abstract base class defining the transport protocol interface
  - `HTTPTransport` - Cloud API transport wrapping `LuxpowerClient`
  - `ModbusTransport` - Local Modbus TCP transport for direct inverter communication
  - `TransportCapabilities` - Dataclass describing transport features (read/write, local/cloud, auth)
  - Factory functions: `create_http_transport()`, `create_modbus_transport()`

- **Unified Data Models** - Transport-agnostic data structures:
  - `InverterRuntimeData` - Real-time inverter metrics (PV, battery, grid, temperatures)
  - `InverterEnergyData` - Energy statistics (today/total for PV, charge, discharge, import, export)
  - `BatteryBankData` - Aggregate battery bank information
  - `BatteryData` - Individual battery module data
  - All dataclasses are frozen (immutable) with validation

- **Modbus TCP Support** - Direct local communication via RS485-to-Ethernet adapters:
  - Efficient register grouping (respects 40-register Modbus limit)
  - Concurrent register group reads for faster data acquisition
  - Consecutive parameter batching for optimized writes
  - Automatic chunking for large parameter reads (>40 registers)
  - Optional dependency: `uv add pylxpweb[modbus]` or `uv add pymodbus`

- **Async Context Manager** - Both transports support `async with` for automatic cleanup:
  ```python
  async with ModbusTransport(host="192.168.1.100", serial="CE12345678") as transport:
      runtime = await transport.read_runtime()
  ```

### Changed

- **pymodbus dependency** - Updated to `>=3.11.4` (latest stable)

### Testing

- **756 unit tests** (all passing)
- **83.46% coverage** (above 80% threshold)
- **Code style**: 100% (ruff: 0 errors)
- **Type safety**: 100% (mypy strict: 0 errors)

## [0.4.4] - 2025-12-31

### Added

- **Automatic parallel group sync** - Auto-sync parallel groups when GridBOSS detected but no parallel data exists ([eg4_web_monitor#72](https://github.com/joyfulhouse/eg4_web_monitor/issues/72)):
  - `client.api.devices.sync_parallel_groups(plant_id)` - Trigger parallel group synchronization
  - `Station._load_devices()` now auto-calls sync when GridBOSS found but parallel groups empty
  - Fixes issue where GridBOSS would disappear if parallel group data wasn't pre-configured

## [0.4.1] - 2025-12-24

### Added

- **Dongle connection status** - New endpoint to check if dongle (datalog) is online ([#59](https://github.com/joyfulhouse/pylxpweb/issues/59)):
  - `DongleStatus` model with `is_online` and `status_text` properties
  - `client.api.devices.get_dongle_status(datalog_serial)` - Check dongle connectivity
  - API returns `msg: "current"` when online, empty when offline
  - Enables detection of stale inverter data when dongle is disconnected

### Example Usage

```python
# Get inverter info to find dongle serial
info = await client.api.devices.get_inverter_info("1234567890")

# Check dongle status
status = await client.api.devices.get_dongle_status(info.datalogSn)
if status.is_online:
    print("Dongle is online - data is current")
else:
    print("Dongle is offline - inverter data may be stale")
```

## [0.3.24] - 2025-12-03

### Fixed

- **Optional parallelGroups in PlantBasic** - Made `parallelGroups` field optional with empty list default to support devices that don't return parallel group data (e.g., 12000XP) (Issue #67 reported by @twistedroutes)

## [0.3.23] - 2025-12-02

### Added

- **NO_BATTERY enum value** - Added `BatteryType.NO_BATTERY` for systems without batteries (PR #61 by @pirate)
- **Optional userChartRecord** - Made `LoginResponse.userChartRecord` optional since some API responses don't include it (PR #61 by @pirate)
- **Public battery_bank property** - Added `inverter.battery_bank` property to expose battery bank data (PR #61 by @pirate)

## [0.3.22] - 2025-12-02

### Fixed

- **Cache invalidation after parameter writes** - Critical bug fix:
  - `write_parameter()` now invalidates cache after successful write
  - `write_parameters()` now invalidates cache after successful write
  - `control_function()` now invalidates cache after successful write
  - Fixes "value bouncing" issue where old values were returned after setting parameters
  - Root cause: API response cache wasn't cleared, so `refresh(force=True)` still returned stale data

### Added

- **discharge_power_limit property** - New inverter property:
  - `inverter.discharge_power_limit` - Get current discharge power limit (0-100%)
  - Returns `None` when parameters not loaded

- **battery_voltage_limits property** - New inverter property for battery protection:
  - `inverter.battery_voltage_limits` - Get all battery voltage limits as dict
  - Returns `max_charge_voltage`, `min_charge_voltage`, `max_discharge_voltage`, `min_discharge_voltage` (in volts)
  - Returns `None` if parameters not loaded or any required voltage limit is missing

### Testing

- ✅ **Total tests**: 652 (all passing)
- ✅ **Coverage**: 84.15%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.21] - 2025-12-02

### Added

- **system_charge_soc_limit property** - New inverter property for accessing the system charge SOC limit:
  - `inverter.system_charge_soc_limit` - Get current system charge SOC limit from cached parameters
  - Returns 0-100 for normal SOC limit, 101 for top balancing mode
  - Returns `None` when parameters not loaded (Home Assistant shows "Unknown" state)
  - Provides parity with `ac_charge_soc_limit` property pattern
  - Used by Home Assistant integration to read current value without API call

### Testing

- ✅ **Total tests**: 646 (all passing)
- ✅ **Coverage**: 83.63%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.20] - 2025-11-28

### Added

- **System charge SOC limit convenience functions** - New API methods for controlling battery charge limits:
  - `set_system_charge_soc_limit(inverter_sn, percent)` - Set the maximum SOC percentage (0-101%)
  - `get_system_charge_soc_limit(inverter_sn)` - Get current system charge SOC limit
  - Value 101 enables top balancing mode (full charge with cell balancing for lithium batteries)
  - Includes validation with clear error messages for out-of-range values

## [0.3.19] - 2025-11-27

### Fixed

- **EU Luxpower API compatibility** - Made `TechInfo` fields optional in `LoginResponse`:
  - `techInfoType2` and `techInfo2` are now optional with `None` defaults
  - EU API returns `techInfoCount: 1` with only one tech info item
  - Fixes authentication failure on `https://eu.luxpowertek.com` (#53)

## [0.3.18] - 2025-11-26

### Removed

- **Monotonic enforcement for energy sensors** - Removed all monotonic value tracking:
  - Daily and lifetime energy properties now return raw scaled API values
  - Home Assistant's `SensorStateClass.TOTAL_INCREASING` handles resets automatically
  - Removed broken date boundary detection that never worked (station lookup failed)
  - Removed `_enforce_monotonic()` methods from `BaseInverter` and `ParallelGroup`
  - Removed tracking variables (`_last_lifetime_*`, `_last_energy_*`)

- **Dead code cleanup** - Removed unused sensor classification constants:
  - `LIFETIME_ENERGY_SENSORS`
  - `DAILY_ENERGY_SENSORS`
  - `MONTHLY_ENERGY_SENSORS`
  - `BATTERY_LIFETIME_SENSORS`

### Changed

- Updated `docs/SCALING_GUIDE.md` to reflect simplified approach
- Energy properties are now simpler and more predictable

### Testing

- ✅ **Total tests**: 637 (all passing)
- ✅ **Coverage**: >82%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.17] - 2025-11-25

### Added

- **Standalone executables** - Pre-built binaries for Windows, macOS, and Linux:
  - No Python installation required
  - Download from GitHub Releases and run directly
  - Built automatically on each release via PyInstaller

- **GitHub Codespaces support** - Run the data collection tool in your browser:
  - One-click setup via "Open in Codespaces" button
  - Pre-configured development environment
  - No local installation needed

- **Zip archive output** - All collected files bundled into a single zip:
  - `pylxpweb_device_data_YYYYMMDD_HHMMSS.zip` created automatically
  - Easy to attach to GitHub issues
  - Individual JSON/MD files also available

- **Pre-filled GitHub issue link** - Automated issue creation:
  - Click the generated URL to open a pre-filled issue
  - Device types, serial numbers, and status auto-populated
  - Feature checklist and firmware version fields included
  - Just attach the zip file and submit

### Changed

- Updated `docs/COLLECT_DEVICE_DATA.md` with three collection options:
  - Option A: Download executable (easiest)
  - Option B: GitHub Codespaces (no download)
  - Option C: Install with Python (for developers)

### Testing

- ✅ **Total tests**: 637 (all passing)
- ✅ **Coverage**: >82%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.16] - 2025-11-25

### Changed

- **Dynamic floating-point precision** - Calculated properties now derive precision from source data scaling:
  - Added `get_precision(ScaleFactor)` and `get_battery_field_precision(field_name)` helper functions
  - `Battery.power` rounds to voltage precision (2 decimals from SCALE_100)
  - `Battery.cell_temp_delta` rounds to temperature precision (1 decimal from SCALE_10)
  - `Battery.cell_voltage_delta` rounds to cell voltage precision (3 decimals from SCALE_1000)
  - Eliminates floating-point artifacts (e.g., `0.0030000000000001137` → `0.003`)

### Testing

- ✅ **Total tests**: 637 (all passing)
- ✅ **Coverage**: >82%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.15] - 2025-11-25

### Removed

- **Battery.max_battery_charge property** - Removed misleading property from individual Battery class:
  - The API returns the bank total (840 Ah) in each individual battery's `maxBatteryCharge` field
  - This was confusing since individual batteries have 280 Ah capacity (not 840 Ah)
  - Use `Battery.current_full_capacity` for individual battery capacity (280 Ah)
  - Use `BatteryBank.max_capacity` for total bank capacity (840 Ah for 3 batteries)

### Testing

- ✅ **Total tests**: 637 (all passing)
- ✅ **Coverage**: >82%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.14] - 2025-11-25

### Changed

- **Logging Level Optimization** - Reduced log verbosity for production use:
  - Changed cache invalidation logs from INFO to DEBUG (hour boundary, cache clearing)
  - Changed authentication routine logs from INFO to DEBUG (login, session expiry, re-auth)
  - Changed date boundary/energy reset logs from INFO to DEBUG (internal state management)
  - Changed plant configuration logs from INFO to DEBUG (fetch details, update config, DST)
  - Kept meaningful configuration changes at INFO level (DST update success)
  - All WARNING and ERROR logs remain unchanged (appropriate for degraded/failed operations)

### Testing

- ✅ **Total tests**: 637 (all passing)
- ✅ **Coverage**: >82%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.13] - 2025-11-24

### Fixed

- **Firmware "Already Latest" Handling** - Fixed incorrect exception when firmware is already up to date:
  - The API returns HTTP 200 with `success=false` and message "The current machine firmware is already the latest version." when firmware is current
  - Previously this raised `LuxpowerAPIError` - now correctly returns `FirmwareUpdateCheck` with `has_update=False`
  - Added `FirmwareUpdateCheck.create_up_to_date()` class method for creating "no update available" responses
  - Added `FIRMWARE_UP_TO_DATE_MESSAGES` constant for message detection (case-insensitive)

### Changed

- **API Documentation Updated** - Updated `docs/luxpower-api.yaml` to document the "already latest" response behavior

### Testing

- ✅ **Total tests**: 640+ (new firmware endpoint tests added)
- ✅ **New test file**: `tests/unit/endpoints/test_firmware_endpoints.py`
- ✅ **Coverage**: >82%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.12] - 2025-11-24

### Changed

- **Code Review Improvements** - Comprehensive code review cleanup:
  - Added status badges to README (CI, Codecov, PyPI, Python version, License)
  - Increased coverage threshold from 70% to 80% (current: 82.88%)
  - Removed TODO comment in control.py (clarified as design note)
  - Deleted constants.py.bak backup file (cleanup from refactoring)

### Testing

- ✅ **Total tests**: 621 (all passing)
- ✅ **Coverage**: 82.88%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.11] - 2025-11-24

### Changed

- **Code Quality** - Refactored logging imports in control and plants endpoints:
  - Moved logging imports to module level (previously inline imports)
  - Improved code consistency and reduced import overhead
  - No functional changes or API modifications

## [0.3.10] - 2025-11-23

### Added

- **Synchronous Firmware Progress Properties** - New convenience properties for Home Assistant integration:
  - `firmware_update_in_progress` (bool) - Synchronous property indicating if update is active
  - `firmware_update_percentage` (int | None) - Synchronous property for progress percentage (0-100)
  - Both properties provide immediate access to cached progress data without async calls
  - Available on all devices with `FirmwareUpdateMixin` (BaseInverter, MIDDevice)

### Changed

- **Enhanced Firmware Update Detection Logic** - More reliable update state detection using multiple indicators:
  - `is_in_progress` now checks: `updateStatus` (UPLOADING/READY) + `isSendStartUpdate=True` + `isSendEndUpdate=False`
  - `is_complete` now checks: `updateStatus` (SUCCESS/COMPLETE) + `isSendEndUpdate=True` + `stopTime` populated
  - Eliminates false positives from completed or failed updates
  - Uses `isSendEndUpdate` field as primary completion indicator (most reliable)
  - More robust handling of edge cases (whitespace in stopTime, etc.)

### Testing

- ✅ **Total tests**: 621 (all passing, +23 from v0.3.9)
- ✅ **Coverage**: 82.66%
- ✅ **New test file**: `test_firmware_device_info.py` with 17 comprehensive detection tests
- ✅ **Property tests**: 6 new tests for synchronous progress properties
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

### Usage Example

```python
# Start firmware update
await device.start_firmware_update()

# Monitor progress with synchronous properties
async def monitor_update():
    while True:
        # Refresh progress data (async)
        await device.get_firmware_update_progress()

        # Access via synchronous properties (no await needed)
        if device.firmware_update_in_progress:
            print(f"Progress: {device.firmware_update_percentage}%")
        else:
            print("Update complete!")
            break

        await asyncio.sleep(30)

# Home Assistant Update Entity example
@property
def in_progress(self) -> bool:
    return self.device.firmware_update_in_progress  # Synchronous!

@property
def update_percentage(self) -> int | None:
    return self.device.firmware_update_percentage  # Synchronous!
```

## [0.3.9] - 2025-11-23

### Added

- **Real-Time Firmware Update Progress Tracking** - Monitor firmware update progress with adaptive caching:
  - New method: `get_firmware_update_progress()` - Get real-time update status with progress percentage
  - Added `in_progress` property to `FirmwareUpdateInfo` - Check if update is currently active
  - Added `update_percentage` property (0-100) - Track update progress during installation
  - Adaptive cache TTLs based on update status:
    - During active updates: 10-second cache for near real-time progress
    - No active update: 5-minute cache to reduce API load
  - Optimistic updates: `start_firmware_update()` immediately sets `in_progress=True` for instant UI feedback
  - Thread-safe cache access with asyncio locks
  - Full Home Assistant Update entity compliance

### Changed

- **Firmware Update Caching Strategy** - Smart cache invalidation based on update state:
  - Cache automatically adjusts TTL when update starts/stops
  - Optimistic cache update eliminates detection delay when starting updates
  - Real-time progress: ~6 API calls per minute during updates
  - Idle operation: ~12 API calls per hour (vs. 3600 without caching)

### Testing

- ✅ **Total tests**: 598 (all passing, +11 from v0.3.8)
- ✅ **Coverage**: >85%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

### Usage Example

```python
# Start firmware update
success = await inverter.start_firmware_update()

# Monitor progress with automatic adaptive caching
while True:
    progress = await inverter.get_firmware_update_progress()
    if not progress.in_progress:
        break
    print(f"Progress: {progress.update_percentage}%")
    await asyncio.sleep(30)  # Poll every 30 seconds
```

## [0.3.8] - 2025-11-23

### Added

- **Firmware Update Convenience Properties** - Added public properties to `FirmwareUpdateMixin` for easy access to cached firmware update information:
  - Added `latest_firmware_version` property - returns latest version string or None
  - Added `firmware_update_title` property - returns update title or None
  - Added `firmware_update_summary` property - returns release summary or None
  - Added `firmware_update_url` property - returns release notes URL or None
  - All properties provide synchronous access to cached data without API calls
  - 6 additional unit tests verifying property behavior (22 total for mixin)

### Fixed

- **Firmware Update Summary Formatting** - Fixed release summary to display version numbers in hexadecimal format:
  - Changed from decimal format (e.g., "v13 → v20") to hex format (e.g., "v0D → v14")
  - Ensures version numbers in summary match firmware version format (e.g., "IAAB-0D00")
  - Affects `release_summary` field in `FirmwareUpdateInfo.from_api_response()`
  - Example: API reports v1=19→22, summary now shows "v13 → v16" (hex) instead of "v19 → v22" (decimal)
  - Added comprehensive test to verify hex formatting for app and parameter updates

### Testing

- ✅ **Total tests**: 587 (all passing, +7 from v0.3.7)
- ✅ **Coverage**: >85%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.7] - 2025-11-23

### Added

- **Firmware Update Detection** - Home Assistant-compatible firmware update detection for inverters and MID devices:
  - Added `FirmwareUpdateInfo` model with all HA Update entity requirements (`installed_version`, `latest_version`, `title`, `release_summary`, `release_url`)
  - Created `FirmwareUpdateMixin` to provide firmware update detection across all device types
  - Applied mixin to `BaseInverter` and `MIDDevice` classes
  - Added `firmware_update_available` property for synchronous cache access (returns `bool | None`)
  - Added `check_firmware_updates()` method with 24-hour TTL caching
  - Added `start_firmware_update()` and `check_update_eligibility()` methods
  - Hexadecimal version format handling: API returns decimal (v1=33) but versions use hex ("fAAB-2122" where 33=0x21)
  - Update detection logic using `pcs1UpdateMatch`/`pcs2UpdateMatch` compatibility flags
  - 27 comprehensive unit tests (11 for model, 16 for mixin)
  - All tests passing (580 total), zero linting/type errors
  - Full OpenAPI documentation with version format examples and detection algorithm

### Testing

- ✅ **Total tests**: 580 (all passing)
- ✅ **Coverage**: >85%
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.6] - 2025-11-22

### Fixed

- **DST State Synchronization** - Fixed Home Assistant DST switch reverting after toggle:
  - `Station.set_daylight_saving_time()` now updates cached `daylight_saving_time` attribute after successful API write
  - Prevents HA switch from reverting to old state when reading cached value
  - Added 3 comprehensive unit tests verifying state synchronization behavior
  - Ensures UI state matches backend state immediately after control operations

## [0.3.5] - 2025-11-22

### Added

- **Parallel Group Energy Pre-Fetching** - Pre-fetch energy data for parallel groups during station load:
  - Added `_warm_parallel_group_energy_cache()` method to `Station` class
  - Parallel group energy sensors now show actual values immediately instead of 0.00 kWh
  - Eliminates initial 0.00 kWh display on integration startup
  - Concurrent execution with graceful error handling (~100ms latency impact)

- **Modular Constants Package** - Split large `constants.py` (1789 lines) into organized package:
  - `constants/api.py` (43 lines) - HTTP codes, device types, retry configuration
  - `constants/devices.py` (98 lines) - Device constants, timezone parsing, MID scaling
  - `constants/locations.py` (227 lines) - Timezone, country, continent, region mappings
  - `constants/registers.py` (965 lines) - Hold/input register definitions, bit manipulation
  - `constants/scaling.py` (486 lines) - ScaleFactor enum, scaling dictionaries, scaling functions
  - `constants/__init__.py` (470 lines) - Re-exports all symbols for 100% backward compatibility
  - Better organization, improved maintainability, easier navigation
  - All existing imports continue to work unchanged

- **Property Mixin Test Coverage** - Added 58 comprehensive tests for property mixins:
  - `InverterRuntimePropertiesMixin`: 28 tests (87% coverage, up from 38%)
  - `MIDRuntimePropertiesMixin`: 30 tests (91% coverage, up from 48%)
  - Voltage/frequency scaling verification, power/temperature no-scaling verification
  - Graceful None handling, type safety verification, edge case coverage
  - Total coverage improved: 73.79% → 80.67% (+6.88%)

### Fixed

- **Battery Property Scaling Corrections**:
  - `charge_max_current`: Corrected to ÷10 scaling (raw 2000 → 200.0A, was incorrectly 20.0A)
  - `charge_voltage_ref`: Corrected to ÷10 scaling (raw 560 → 56.0V, was incorrectly 5.6V)
  - `type_text`: Now shows "Lithium" fallback when API returns empty string

- **Battery Capacity Percentage Rounding** - Round calculated capacity percentage to nearest integer:
  - Fixed excessive precision (82.8571428571429% → 83%)
  - When API doesn't provide `currentCapacityPercent`, calculate from `currentRemainCapacity / currentFullCapacity * 100`
  - Uses API value when available (already an integer), rounds calculated values
  - Also rounded `battery_bank.current_capacity` to 1 decimal place (e.g., 596.4 Ah)

- **Integration Test Rate Limiting** - Implemented API throttling to prevent rate limiting errors:
  - Centralized fixtures in `conftest.py` (removed duplicate client fixtures from 4 test files)
  - Added global 500ms API throttling between all API calls
  - Prevents repeated login errors (DATAFRAME_TIMEOUT) and mounting errors
  - Maintains function scope for proper test isolation
  - Simpler than module/session-scoped async fixtures (avoids pytest-asyncio limitations)

### Changed

- **Code Quality Improvements**:
  - Module-level imports in property mixins (eliminates per-call import overhead)
  - Extracted `_is_cache_expired()` helper method in `BaseInverter`
  - Improved code readability and DRY principle
  - Cleaner `refresh()` method with reduced duplication

### Testing

- ✅ **Total tests**: 550 (492 unit + 58 integration)
- ✅ **Coverage**: 80.67% (improved from 73.79%)
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)

## [0.3.4] - 2025-11-22

### Added

- **Optimized CI/CD Workflows** - Industry-standard CI/CD pipeline with automated release process:
  - **CI workflow**: Only runs on PRs (not on merge to main) to eliminate redundant runs
  - **Release workflow**: Auto-creates GitHub releases from version tags
  - **Publish workflow**: Removes redundant testing (trusts PR checks), publishes to TestPyPI and PyPI
  - New file: `.github/workflows/release.yml` - Auto-create releases from tags
  - New file: `.github/WORKFLOWS.md` - Complete workflow documentation
  - Eliminates redundant CI runs (was 3x per release, now 1x)
  - Faster releases: 17 min → 7 min (10 min savings)

- **Branch Protection** - Configured via script to enforce quality standards:
  - Require PR before merging (no direct commits to main)
  - Require 'CI Success' status check
  - Require branches up-to-date before merge
  - Dismiss stale reviews on new commits
  - Enforce for admins
  - Block force pushes and deletions
  - New file: `.github/setup-branch-protection.sh` - One-time setup script

### Changed

- **Release Process** - Now fully automated:
  1. Create PR with version bump
  2. Merge after CI passes
  3. Tag: `git tag v0.3.4 && git push origin v0.3.4`
  4. Automatic: Release created → Package published to PyPI

### Benefits

- Prevents untested code from reaching main
- Automated release process: git tag → auto-release → auto-publish
- Consistent quality enforcement across all contributors
- Faster, more reliable releases

## [0.3.3] - 2025-11-22

### Added

- **Transient Error Retry** - Automatic retry for hardware communication timeouts:
  - Added `MAX_TRANSIENT_ERROR_RETRIES = 3` configuration constant
  - Added `TRANSIENT_ERROR_MESSAGES` set with 5 known transient errors (`DATAFRAME_TIMEOUT`, `TIMEOUT`, `BUSY`, `DEVICE_BUSY`, `COMMUNICATION_ERROR`)
  - Implemented automatic retry logic in `LuxpowerClient._request()` with exponential backoff (1s → 2s → 4s)
  - Non-transient errors (e.g., `apiBlocked`) fail immediately without retry
  - Retry count preserved across re-authentication
  - 14 unit tests in `test_transient_error_retry.py` (100% passing)
  - 5 integration tests in `test_transient_error_resilience.py` (100% passing)

### Fixed

- **Parameter Initialization** - Fixed incorrect initial values for Home Assistant sensors:
  - Changed `_get_parameter()` return type from `-> int | float | bool` to `-> int | float | bool | None`
  - Returns `None` when `self.parameters is None` (parameters not yet loaded)
  - Updated 7 parameter properties to return `| None`: `battery_soc_limits`, `ac_charge_power_limit`, `pv_charge_power_limit`, `grid_peak_shaving_power_limit`, `ac_charge_soc_limit`, `battery_charge_current_limit`, `battery_discharge_current_limit`
  - Home Assistant sensors now show "Unknown" state instead of incorrect defaults (False/0) on startup
  - 8 unit tests in `test_parameter_initialization.py` (100% passing)

- **Exception Handling** - Fixed double-wrapping of `LuxpowerAPIError` exceptions:
  - Added explicit exception re-raising before generic `except Exception` handler
  - Transient error exceptions now propagate correctly without "Unexpected error" wrapping

### Testing

- Added 27 new tests (22 unit + 5 integration)
- Total test count: 492 unit tests + 67 integration tests (100% passing)
- Zero linting errors (ruff check)
- Zero type errors (mypy --strict)

## [0.3.1] - 2025-11-21

### Changed

- **Code Quality Review** - Comprehensive code review against CLAUDE.md standards and Python best practices:
  - Fixed broad exception suppression in `parallel_group.py` (changed from `suppress(Exception)` to specific `LuxpowerAPIError` and `LuxpowerConnectionError`)
  - Refactored `Station._load_devices()` to reduce complexity from 21 to 6 by extracting 6 helper methods:
    - `_get_device_list()` - Fetch devices from API
    - `_find_gridboss()` - Find GridBOSS device
    - `_get_parallel_groups()` - Query parallel group configuration
    - `_create_parallel_groups()` - Create ParallelGroup objects
    - `_assign_devices()` - Assign devices to groups
    - `_assign_mid_device()` / `_assign_inverter()` - Device-specific assignment logic
  - Improved code maintainability with single-responsibility helper methods
  - Enhanced readability with clear data flow and reduced nesting
  - All linting checks passing (ruff check, ruff format)
  - All type checks passing (mypy --strict, 0 errors)
  - Test coverage improved to 74.93%

### Testing

- ✅ **Unit tests**: 479 passed, 0 failed
- ✅ **Coverage**: 74.93% (exceeds 70% requirement, improved from 74.86%)
- ✅ **Code style**: 100% (ruff: 0 errors)
- ✅ **Type safety**: 100% (mypy strict: 0 errors)
- ✅ **All quality checks passing**: ruff, mypy strict mode, pytest

### Documentation

- Added comprehensive code review document (`docs/claude/CODE_REVIEW_2025-11-21_v2.md`):
  - Detailed analysis of 7 review areas (type hints, async patterns, error handling, etc.)
  - Before/after examples of improvements
  - Test results and quality metrics
  - Recommendations for future improvements

## [0.2.7] - 2025-11-21

### Added

- **TTL-Based Caching** - Comprehensive caching system for inverter data to reduce API calls:
  - Runtime data: 30-second cache (inverter metrics refresh frequently)
  - Energy statistics: 5-minute cache (daily/monthly totals change slowly)
  - Battery data: 30-second cache (battery metrics refresh frequently)
  - Parameters: 1-hour cache (parameter settings change infrequently)
  - Automatic cache invalidation on successful parameter writes
  - 10 new unit tests for caching behavior validation

### Changed

- **Parameter Architecture Refactored** - Major API improvement for parameter access:
  - Converted async parameter getter methods to synchronous properties (e.g., `await inverter.get_ac_charge_power()` → `inverter.ac_charge_power_limit`)
  - Properties: `ac_charge_power_limit`, `pv_charge_power_limit`, `battery_soc_limits`, `battery_charge_amps`, `battery_discharge_amps`, `time_slot_limits`, `quick_charge_discharge_limits`
  - Parameters automatically fetched on first access or when cache expires
  - Integrated parameter fetching into `refresh()` cycle with `include_parameters=True` flag
  - Deprecated `read_parameters()` method with migration guidance to properties

- **Concurrent Parameter Fetching** - Added `_fetch_parameters()` internal method:
  - Fetches all 3 register ranges (0-127, 127-254, 240-367) concurrently using `asyncio.gather()`
  - Reduces parameter fetch time from ~1.5s sequential to ~0.5s parallel
  - Integrated into cache refresh logic

### Fixed

- **Integration Test Compatibility** - Updated integration tests to use new property-based API:
  - Replaced `await inverter.get_battery_soc_limits()` with `inverter.battery_soc_limits` property
  - Replaced `await inverter.get_ac_charge_power()` with `inverter.ac_charge_power_limit` property
  - Added `await inverter.refresh(include_parameters=True)` before accessing properties
  - All integration tests passing with new architecture

### Migration Guide

**Breaking Change**: Parameter getter methods replaced with properties.

Before (v0.2.6):
```python
await inverter.refresh()
soc_limits = await inverter.get_battery_soc_limits()
ac_power = await inverter.get_ac_charge_power()
```

After (v0.2.7):
```python
await inverter.refresh(include_parameters=True)  # Optional: fetch parameters during refresh
soc_limits = inverter.battery_soc_limits  # Property access (auto-fetches if needed)
ac_power = inverter.ac_charge_power_limit  # Property access (uses 1-hour cache)
```

### Testing

- ✅ **Unit tests**: 10 new caching tests in `test_caching.py`, all passing
- ✅ **Integration tests**: Updated for new property syntax, all passing
- ✅ **All quality checks passing**: ruff, mypy strict mode, pytest

## [0.2.6] - 2025-11-20

### Fixed

- **Device Model Information** (Issue #18) - Fixed device model names not being properly populated on inverter objects:
  - Changed `Station._load_devices()` to use `deviceTypeText` field from `InverterOverviewItem` API response
  - Previous code incorrectly tried to use `deviceTypeText4APP` which doesn't exist on that endpoint
  - Model is now reliably available immediately after `Station.load()` with human-readable names like "18KPV", "FlexBOSS21", "Grid Boss"
  - Added `model` property to `BaseDevice` and override in `BaseInverter` for consistent access
  - Added 5 new unit tests and 1 integration test to verify model property behavior
  - Model remains stable after refresh operations (not affected by runtime data)

### Changed

- **Model Property**: Changed from simple attribute to computed property with fallback to "Unknown" if not set

### Testing

- ✅ **Unit tests**: 48 passed in test_base.py (5 new model property tests)
- ✅ **Integration tests**: 1 new test verifies model is set correctly from API and remains stable
- ✅ **All quality checks passing**: ruff, mypy strict mode, pytest

## [0.2.5] - 2025-11-20

### Fixed

- **Dependency Compatibility**: Lowered pydantic requirement from `>=2.12.4` to `>=2.12.0` for Home Assistant compatibility (HA uses pydantic 2.12.2)

## [0.2.4] - 2025-11-20

### Added

- **Working Mode Controls** (Issue #16) - New convenience methods on `BaseInverter` for working mode operations:
  - `enable_ac_charge_mode()` / `disable_ac_charge_mode()` / `get_ac_charge_mode_status()` - Control AC charge from grid
  - `enable_pv_charge_priority()` / `disable_pv_charge_priority()` / `get_pv_charge_priority_status()` - Control PV charge priority mode
  - `enable_forced_discharge()` / `disable_forced_discharge()` / `get_forced_discharge_status()` - Control forced discharge mode
  - `enable_peak_shaving_mode()` / `disable_peak_shaving_mode()` / `get_peak_shaving_mode_status()` - Control grid peak shaving
  - Corresponding API endpoints added to `ControlEndpoints` for low-level access
  - All methods use the existing `control_function()` infrastructure with function parameter names (FUNC_AC_CHARGE, FUNC_FORCED_CHG_EN, FUNC_FORCED_DISCHG_EN, FUNC_GRID_PEAK_SHAVING)
  - Comprehensive unit tests (24 new tests: 12 for BaseInverter methods, 12 for endpoint methods)
  - Integration tests (4 tests with read-then-restore pattern for safe live API testing)

## [0.2.3] - 2025-11-20

### Added

- **Operating Mode Control** - New operating mode control for inverters with `OperatingMode` enum:
  - `OperatingMode.NORMAL` - Normal operation mode
  - `OperatingMode.STANDBY` - Standby mode (inverter disabled)
  - `set_operating_mode(mode)` - Set inverter operating mode
  - `get_operating_mode()` - Get current operating mode (reads FUNC_EN register bit 9)

- **Quick Charge Control** - Convenience methods on `BaseInverter` for quick charge operations:
  - `enable_quick_charge()` / `disable_quick_charge()` - Control quick charge operation
  - `get_quick_charge_status()` - Check if quick charge is active (returns bool)

- **Quick Discharge Control** - New quick discharge endpoints and convenience methods:
  - API: `start_quick_discharge()` / `stop_quick_discharge()` in `ControlEndpoints`
  - `BaseInverter`: `enable_quick_discharge()` / `disable_quick_discharge()`
  - `get_quick_discharge_status()` - Check if quick discharge is active (returns bool)
  - Uses shared `quickCharge/getStatusInfo` endpoint for status (returns both charge & discharge status)

- **API Discovery** - Documented quick discharge endpoints in OpenAPI spec:
  - `/web/config/quickDischarge/start` - Start quick discharge operation
  - `/web/config/quickDischarge/stop` - Stop quick discharge operation
  - Updated `QuickChargeStatus` model with `hasUnclosedQuickDischargeTask` field
  - Note: No separate `quickDischarge/getStatusInfo` endpoint (returns HTTP 404)

- **Diagnostic Data Collection Tool** (`utils/collect_diagnostics.py`) - Comprehensive diagnostic data collection utility for support and troubleshooting:
  - Automatically collects station information, device hierarchy, runtime data, energy statistics, battery data, and parameter settings
  - Sanitizes sensitive information by default (serial numbers, addresses, GPS coordinates)
  - Collects 367 registers for standard inverters, 508 registers for MID devices (GridBOSS)
  - Outputs JSON file with complete system state for support tickets
  - CLI tool: `python -m utils.collect_diagnostics --username USER --password PASS`
  - Comprehensive documentation in `utils/README.md`

### Changed

- **Project Structure Cleanup**:
  - Moved development/research scripts from root and `utils/` to `research/` directory (gitignored)
  - Cleaned up `utils/` to contain only user-facing utilities: `collect_diagnostics.py`, `json_to_markdown.py`, `map_registers.py`
  - Removed local testing script `verify_cicd.sh`

- **Coverage Reports**:
  - Added `coverage.json` to `.gitignore` to prevent test artifacts from being tracked

### Design Decisions

- **Operating Mode vs. Quick Charge/Discharge**: Operating mode (NORMAL/STANDBY) is distinct from quick charge/discharge operations, which are functions that work independently alongside operating modes
- **Status Methods Return Bool**: Convenience methods like `get_quick_charge_status()` return `bool` for simplicity rather than the full `QuickChargeStatus` object
- **Shared Status Endpoint**: Quick discharge status is retrieved via `quickCharge/getStatusInfo` endpoint, which returns both charge and discharge status in a single response

### Testing

- ✅ **Unit tests**: 335 passed (31 new tests added)
- ✅ **Coverage**: >83% (new operating mode and quick charge/discharge code fully covered)
- ✅ **All quality checks passing**: linting, type checking, coverage

### Notes

- Resolves Issue #14 - Operating mode control and quick charge/discharge support
- All changes are backward compatible
- No integration tests for quick charge/discharge operations (safety concern with live electrical systems)

## [0.2.2] - 2025-11-20

### Fixed

- **Integration Test Failures** - Resolved all integration test failures caused by API changes:
  - Fixed property name mismatches (`station.plant_id` → `station.id`, `group.group_id` → `group.name`)
  - Fixed async/await for `get_total_production()` method
  - Fixed response format for `get_total_production()` (now returns `today_kwh`, `lifetime_kwh`)
  - Fixed timestamp access (`_last_refresh` is private attribute)

- **SOC Limit Parameter API Issue** - Fixed critical bug in `set_battery_soc_limits()`:
  - API expects parameter NAMES (e.g., `"HOLD_DISCHG_CUT_OFF_SOC_EOD"`) not register numbers (e.g., `105`)
  - Changed implementation to use `write_parameter()` (singular) with proper format: `holdParam="HOLD_DISCHG_CUT_OFF_SOC_EOD"`, `valueText="20"`
  - Resolved HTTP 400 errors from malformed parameter write requests
  - Updated unit tests to verify correct API contract

### Changed

- **Control Operations Test Cleanup**:
  - Removed dangerous `write_parameters` roundtrip test (was attempting to write 0 to register 21, which would disable all functions)
  - Fixed `test_read_parameters` to expect parsed parameter names (`FUNC_*` instead of `reg_21`)
  - Updated SOC limit test to verify API success without value verification (inverters may have undocumented validation rules)

### Test Results

- ✅ **Unit tests**: 344 passed
- ✅ **Integration tests**: 40 passed, 9 skipped
- ✅ **All quality checks passing**: linting, type checking, coverage

## [0.2.1] - 2025-11-20

### Added

- **Battery Current Control Convenience Methods** - Four new convenience methods in `ControlEndpoints` for managing battery charge and discharge current limits:
  - `set_battery_charge_current(inverter_sn, amperes)` - Set battery charge current limit (0-250 A) with validation and safety warnings
  - `set_battery_discharge_current(inverter_sn, amperes)` - Set battery discharge current limit (0-250 A) with validation and safety warnings
  - `get_battery_charge_current(inverter_sn)` - Get current battery charge current limit
  - `get_battery_discharge_current(inverter_sn)` - Get current battery discharge current limit

- **Comprehensive Documentation**:
  - `docs/PARAMETER_REFERENCE.md` - Complete parameter catalog for Luxpower/EG4 API (400+ lines)
  - `docs/claude/BATTERY_CURRENT_CONTROL_IMPLEMENTATION.md` - Implementation guide with use cases (600+ lines)
  - `docs/claude/CONVENIENCE_FUNCTIONS_ANALYSIS.md` - Analysis of convenience function patterns (400+ lines)
  - `docs/claude/GAP_VERIFICATION.md` - Feature parity verification with EG4 Web Monitor HA integration
  - `docs/claude/RELEASE_v0.3_NOTES.md` - Complete release notes with examples and use cases

### Features

**Battery Current Control** convenience methods provide:
- Self-documenting API with clear method names
- Input validation (0-250 A range with `ValueError` on invalid input)
- Safety warnings for high values (>200 A)
- Comprehensive docstrings with use case examples
- Power calculation references (e.g., 50A = ~2.4kW at 48V)
- Type hints for IDE autocomplete

**Common Use Cases**:
- Prevent inverter throttling during high solar production
- Time-of-use (TOU) rate optimization
- Battery health management (gentle charging)
- Emergency power management during grid outages
- Weather-based automation

### Changed

- Updated `docs/GAP_ANALYSIS.md` to track v2.2.7 features from EG4 Web Monitor HA integration

### Documentation

- Added comprehensive examples for battery current control automation
- Added safety considerations and battery limit guidelines
- Added power calculation reference tables for 48V systems
- Added migration guide from generic `write_parameter()` to convenience methods

### Notes

- All changes are backward compatible - no breaking changes
- Generic `write_parameter()` method still available
- Based on features added to EG4 Web Monitor HA integration v2.2.6 (November 2025)
- Convenience methods delegate to existing `write_parameter()` and `read_device_parameters_ranges()` methods

## [0.2.0] - 2025-11-19

### Added

- **Object-Oriented Device Hierarchy** - New `Station` and `Inverter` classes for intuitive device management
- **Cached Data Access** - Efficient caching with `_load_devices()` to minimize API calls
- **Helper Methods** - Eight control helper methods added to `ControlEndpoints`:
  - `enable_battery_backup()` / `disable_battery_backup()`
  - `enable_quick_charge()` / `disable_quick_charge()`
  - `enable_forced_charge()` / `disable_forced_charge()`
  - `enable_forced_discharge()` / `disable_forced_discharge()`
- **Session Management Methods** - `invalidate_cache()` and `invalidate_all_caches()` for cache control
- **Register Mapping** - Complete parameter register catalog in `src/pylxpweb/registers.py`

### Changed

- Improved `LuxpowerClient` with separate API and control endpoints
- Enhanced type safety with Pydantic v2 models
- Better session handling with automatic re-authentication

### Fixed

- Resolved mypy type errors and API namespace issues
- Fixed Pydantic model handling in `Station._load_devices`
- Optimized `Station._load_devices` with concurrent API calls

### Documentation

- Added comprehensive 100% parity assessment with EG4 Web Monitor integration
- Updated API documentation with latest endpoints
- Added register mapping documentation

## [0.1.1] - 2025-11-15

### Fixed

- Fixed package structure and imports
- Improved error handling for authentication failures
- Better session cookie management

## [0.1.0] - 2025-11-14

### Added

- Initial release of pylxpweb
- Core `LuxpowerClient` with async/await support
- Authentication and session management
- Plant/station discovery
- Device enumeration and hierarchy
- Runtime data retrieval (inverter, battery, GridBOSS)
- Energy statistics
- Control operations (parameter read/write)
- Comprehensive type hints with mypy strict mode
- Data scaling utilities
- Custom exception hierarchy
- Basic test suite
- API documentation

### Features

- Multi-region support (US Luxpower, EU Luxpower, EG4 Electronics)
- Configurable base URL
- Session injection support (Home Assistant integration ready)
- Automatic session renewal
- Retry logic with exponential backoff
- Smart caching with configurable TTL
- Production-ready error handling

### Documentation

- Complete API reference (`docs/api/LUXPOWER_API.md`)
- Development guidelines (`CLAUDE.md`)
- OpenAPI 3.0 specification (`docs/luxpower-api.yaml`)
- Usage examples in README
- Comprehensive docstrings

---

## Version History Summary

- **v0.3.23** (2025-12-02): NO_BATTERY enum, optional userChartRecord, battery_bank property (PR #61)
- **v0.3.22** (2025-12-02): Cache invalidation fix, discharge_power_limit, battery_voltage_limits properties
- **v0.3.21** (2025-12-02): Added `system_charge_soc_limit` property to BaseInverter
- **v0.3.20** (2025-11-28): System charge SOC limit convenience functions (set/get)
- **v0.3.13** (2025-11-24): Fixed firmware "already latest" exception - now returns proper FirmwareUpdateCheck
- **v0.3.12** (2025-11-24): Code review improvements - badges, coverage threshold, cleanup
- **v0.3.11** (2025-11-24): Code quality - logging imports refactored
- **v0.3.10** (2025-11-23): Synchronous firmware progress properties
- **v0.3.9** (2025-11-23): Real-time firmware update progress tracking with adaptive caching
- **v0.3.8** (2025-11-23): Firmware update convenience properties and summary formatting
- **v0.3.7** (2025-11-23): Firmware update detection for HA Update entities
- **v0.3.6** (2025-11-22): DST state synchronization fix
- **v0.3.5** (2025-11-22): Integration test optimizations, battery property fixes, constants refactoring, property mixin tests
- **v0.3.4** (2025-11-22): CI/CD workflow optimizations, branch protection, automated releases
- **v0.3.3** (2025-11-22): Transient error retry, parameter initialization fixes
- **v0.3.1** (2025-11-21): Code quality review and refactoring
- **v0.3.0** (2025-11-21): Python best practices refactoring
- **v0.2.8** (2025-11-21): DST auto-detection with manual sync
- **v0.2.7** (2025-11-21): Caching and parameter architecture refactor
- **v0.2.6** (2025-11-21): Device model information fix
- **v0.2.5** (2025-11-21): Home Assistant compatibility fix
- **v0.2.4** (2025-11-21): Working mode controls
- **v0.2.3** (2025-11-20): Operating mode control, quick charge/discharge support, diagnostic tool
- **v0.2.2** (2025-11-20): Integration test fixes, SOC limit API correction
- **v0.2.1** (2025-11-20): Battery current control convenience methods, comprehensive documentation
- **v0.2.0** (2025-11-19): Object-oriented device hierarchy, helper methods, register mapping
- **v0.1.1** (2025-11-15): Bug fixes and improvements
- **v0.1.0** (2025-11-14): Initial release with core functionality

[Unreleased]: https://github.com/joyfulhouse/pylxpweb/compare/v0.12.1...HEAD
[0.12.1]: https://github.com/joyfulhouse/pylxpweb/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/joyfulhouse/pylxpweb/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/joyfulhouse/pylxpweb/compare/v0.9.40...v0.10.0
[0.10.0b26]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b25...v0.10.0b26
[0.10.0b18]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b17...v0.10.0b18
[0.10.0b17]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b16...v0.10.0b17
[0.10.0b16]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b15...v0.10.0b16
[0.10.0b15]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b14...v0.10.0b15
[0.10.0b12]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b11...v0.10.0b12
[0.10.0b11]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b10...v0.10.0b11
[0.10.0b10]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b9...v0.10.0b10
[0.10.0b9]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b8...v0.10.0b9
[0.10.0b8]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b7...v0.10.0b8
[0.10.0b7]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b5...v0.10.0b7
[0.10.0b5]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b4...v0.10.0b5
[0.10.0b4]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b3...v0.10.0b4
[0.10.0b3]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b2...v0.10.0b3
[0.10.0b2]: https://github.com/joyfulhouse/pylxpweb/compare/v0.10.0b1...v0.10.0b2
[0.10.0b1]: https://github.com/joyfulhouse/pylxpweb/compare/v0.9.39b11...v0.10.0b1
[0.9.32]: https://github.com/joyfulhouse/pylxpweb/compare/v0.9.29...v0.9.32
[0.9.29]: https://github.com/joyfulhouse/pylxpweb/compare/v0.9.26...v0.9.29
[0.9.26]: https://github.com/joyfulhouse/pylxpweb/compare/v0.9.17...v0.9.26
[0.9.17]: https://github.com/joyfulhouse/pylxpweb/compare/v0.9.0...v0.9.17
[0.9.0]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.23...v0.9.0
[0.3.23]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.22...v0.3.23
[0.3.22]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.21...v0.3.22
[0.3.21]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.20...v0.3.21
[0.3.20]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.19...v0.3.20
[0.3.19]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.18...v0.3.19
[0.3.18]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.17...v0.3.18
[0.3.17]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.16...v0.3.17
[0.3.16]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.15...v0.3.16
[0.3.15]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.14...v0.3.15
[0.3.14]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.13...v0.3.14
[0.3.13]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.12...v0.3.13
[0.3.12]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.11...v0.3.12
[0.3.11]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.10...v0.3.11
[0.3.10]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.9...v0.3.10
[0.3.9]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.8...v0.3.9
[0.3.8]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.7...v0.3.8
[0.3.7]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.6...v0.3.7
[0.3.6]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.1...v0.3.3
[0.3.1]: https://github.com/joyfulhouse/pylxpweb/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.8...v0.3.0
[0.2.8]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.7...v0.2.8
[0.2.7]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.6...v0.2.7
[0.2.6]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/joyfulhouse/pylxpweb/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/joyfulhouse/pylxpweb/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/joyfulhouse/pylxpweb/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/joyfulhouse/pylxpweb/releases/tag/v0.1.0
