# Regression baseline per product line

These tests record what every product line gets from pylxpweb today. A
refactor must leave every snapshot unchanged.

## What is recorded

`snapshots/<device>.txt` holds, for each of the 15 devices and each path
(cloud, Modbus TCP, WiFi dongle, hybrid):

| Section | Content |
|---|---|
| `identity` | Class, model, family, features |
| `register set` | Registers the family decodes |
| `requests` | Register reads or HTTP calls of a connect and a refresh, with their bytes |
| `values` | Decoded values, with the register, raw word, scale and unit where they are known |
| `named reads`, `named writes` | Parameters by name, including names that belong to the other kind of device (inverter or GridBOSS) |
| `writes` | Each control method, with the frame or the HTTP request it sends |
| `register access` | Reads and writes by address or name, also when the device refuses the write (Modbus and cloud) |
| `limits` | The lowest and highest value each control accepts |

The dongle and hybrid sections hold only what differs from Modbus.

`snapshots/library-*.txt` holds what does not depend on a device: register
tables, parameter names, read groups, transport timing and public names.

Names that a module only imports for its own use are not public and not
recorded, unless the module lists them in `__all__` or is a package.

A snapshot says what the code does today. It does not say that this is right.

## What is not recorded

A refactor in one of these areas needs its own tests. Most have some elsewhere in
`tests/unit`.

- `Station` and `ParallelGroup`: loading, refreshing all devices, group totals
- When something is read again: cache times, parameter cache after a write
- Fallback to the cloud when a link drops, except for the calls listed under
  `HybridTransport`
- Rejection of corrupt data (`validate_data` is off here, eg4_web_monitor turns it on)
- The clock: reading, setting and keeping time
- Firmware updates
- The serial transport and the direct battery connection
- Retries, waits and time-outs

## Where the input comes from

`devices/*.json` holds words and cloud parameters recorded from real devices,
with the source in `source`. Serial numbers are replaced. Registers that were
not recorded get made-up values, so that every decoder has something to decode.
For a device with few recorded words, a snapshot can prove "unchanged", not
"correct". Only five devices have more than five recorded input registers.
The first lines of each snapshot say how much was recorded and how much is
SYNTHETIC. The UNKNOWN device is entirely synthetic.

The transports talk to servers on 127.0.0.1 that speak Modbus TCP, the dongle
protocol and the portal's HTTP. No device is contacted. Waits between requests
are turned off, so these tests do not cover timing on the wire. The default
waits are recorded in `library-reads.txt`.

## When a test fails

The message names the device, the path and the value, with the old and the new
value. In a refactor, that is a regression: fix the code.

If the change is intended, it belongs in its own pull request. Record it and
check the diff line by line:

    python -m tests.unit.regression.update            # everything
    python -m tests.unit.regression.update 18KPV      # one device
    python -m tests.unit.regression.update library

New public names do not fail the test. A name that goes away or changes does.
If you move a function or class and import it back into its old module, the test
says `now: from <new module>`: the old import still works.
