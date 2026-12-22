# Live register observations

Observations of one site on 2026-12-21, read-only, for comparison with the Codex map (#449) and the Opus map (#450).
The data is in [observations.yaml](observations.yaml): one entry per register with its observed values, cloud field and confidence.

## Main results

- **H20 is a plain number from 0 to 7 on the 18KPV.** A later write test stored and read back every value ([LIVE-WRITES.md](LIVE-WRITES.md)). On one LXP-LB-BR site the mode is the low byte, with an unexplained 0x02 in the high byte. The off-grid XP models give the values other meanings ([FIRMWARE.md](FIRMWARE.md#other-families)).
- **AC charge windows are packed times.** H68-H73 each hold the hour in the low byte and the minute in the high byte. The library's names for these six registers are wrong.
- **H176 and H177 use steps of 0.1 kW.** The library and the vendor table both say 1 W. Several other vendor units also do not fit these devices; they are listed below.
- **The portal returns names that do not apply to the device it is reading.** A name in a portal response is not proof that the register has that meaning on that model.

## Coverage

Each row counts entries. An entry is one register, except for 32-bit values, the four weekly schedule blocks, and battery registers that hold two values.

| Space | Live-confirmed | Cloud-correlated | Vendor-documented | Inferred | Total |
|---|---:|---:|---:|---:|---:|
| Inverter holding | 53 | 205 | 43 | 0 | 301 |
| GridBOSS holding | 32 | 216 | 0 | 53 | 301 |
| Inverter input | 26 | 42 | 99 | 17 | 184 |
| GridBOSS input | 12 | 38 | 0 | 42 | 92 |
| Battery block (input 5002+) | 12 | 4 | 0 | 5 | 21 |
| **Total** | **135** | **505** | **142** | **117** | **899** |

Named bits and bit groups inside packed registers are graded separately: 12 live-confirmed and 196 cloud-correlated. A packed register takes the grade of its weakest field.

| Grade | Meaning here |
|---|---|
| Live-confirmed | The name and decode were seen live and checked a second way: another value, another device, or Home Assistant's own local read. |
| Cloud-correlated | A cloud field is tied to the register, but a single value, a zero or a look-alike leaves part of the decode open. |
| Vendor-documented | Only the vendor protocol table names it. |
| Inferred | Library definition or reasoning only, or the live data disagrees with the claim. |

Grades cover address, name and encoding. They do not cover what a setting does when it is changed.

## Devices

| Device | Firmware | H19 |
|---|---|---:|
| 18KPV | fAAB-2727 | 2092 (0x082C) |
| FlexBOSS21 | FAAB-2727 | 10284 (0x282C) |
| GridBOSS | IAAB-1600 | 50 (0x0032) |

There is one of each model, on one firmware version each. Nothing here covers LXP or off-grid models.

## Method

1. **Holding registers.** The portal's parameter read returns both named values and the raw words. Reading one register at a time ties each name to one address. The clock at H12-H14 advanced between reads, so these reads are live and not cached.
2. **Local check for holding registers.** The running Home Assistant integration reads H0-H249 over local Modbus. Its control values were compared with the raw words: 95 of 99 agree. The exceptions are H221 (raw 255, shown as unknown) and H234 (Home Assistant shows its own stored preference).
3. **Input registers.** The portal has no raw read for these. Cloud runtime, energy, battery and GridBOSS fields were compared with the values Home Assistant polls locally, at each cloud upload (up to 13 for the 18KPV, 12 for the FlexBOSS21 and 16 for the GridBOSS). A match counts as unique only if no other local series fits as well. Device clocks and polling put the two sources 12 to 15 seconds apart. That offset was fitted once per device from the power values and then used for every field, with a window of 25 seconds either side.
4. **Vendor tables.** The EG4 18KPV-12LV and Lux Power protocol documents supply names and units where nothing live does. Page references are in the entries.

During these observations, no register or setting was written, no Home Assistant service was called, and no connection was opened to a dongle or gateway. Portal parameter reads do pass through the dongles. Entity availability in Home Assistant was the same before and after the first full read.

## H20

| Device | Raw | Portal | Home Assistant (local read) |
|---|---:|---:|---|
| 18KPV | 0 | 0 | NO PV |
| FlexBOSS21 | 4 | 4 | PV1 & PV2 |

These reads alone confirm the name and two values of the enum. They cannot show what a nonzero high byte means, because both devices read 0 there. An LXP-LB-BR owner has since read 0x0200-0x0207 for modes 0-7 ([eg4_web_monitor#798](https://github.com/joyfulhouse/eg4_web_monitor/issues/798)), so on that site the low byte is the mode. Only the constant 0x02 is unexplained.

A write test the next day set the 18KPV to each value from 1 to 7 and back to 0. Every value read back exactly, with a zero high byte. See [LIVE-WRITES.md](LIVE-WRITES.md).

[FIRMWARE.md](FIRMWARE.md) adds static analysis of one FAAB-27 image: it accepts only 0-7 as a whole word and always returns a zero high byte. The LXP-LB-BR firmware was not available, so the source of the 0x02 could not be checked.

On the GridBOSS, H20 is a different register: two bits per smart port. Port 1 reads 2 (AC couple), and Home Assistant agrees.

## Other packed registers

| Register | Layout seen | Open points |
|---|---|---|
| H0-H1 | 32-bit model word, low word first. Power rating is bits 5-7 of H0, plus 8 when H1 bit 8 is set. | Other model subfields not placed |
| H12-H14 | Year and month, day and hour, minute and second; first item in the low byte | None |
| H19 | Low byte 44 on both inverters. ODM code starts at bit 9 (value 4). Machine type starts at bit 13 (0 and 1). | Field widths |
| H21 | 16 enable bits. All values fit the vendor order. | Individual positions: each has at least 3 candidates |
| H68-H73, H76-H81, H84-H89 | Hour in the low byte, minute in the high byte; three start and end pairs per schedule | None for the layout; windows set to 00:00 are graded lower |
| H110 | Bits 5 and 10 are set. The vendor table makes them the CT sample ratio (bits 5-6, value 1) and "take load together" (bit 10). | Live values alone would also fit the two swapped. Bits 8-9 and 11-13 read 0 |
| H113 | 257 on both inverters, 1 on the GridBOSS | The vendor's split into two bytes was not tested |
| H179 | 16 names in vendor bit order. Bits 6 and 7 are placed uniquely. | Other positions rest on the order |
| H224 | Version in the low byte, screen type in bit 8, ODM from bit 9 | ODM width |
| H226 | Bit 3 run without grid, bit 10 GridBOSS enable; both unique | Bits 4-6 |
| H233 | Bit 12 sporadic charge; unique | Other bits |
| GridBOSS H229 | Bit 8 AC couple port 1; unique | Other positions follow the portal order |
| GridBOSS H230-H233, H242-H245, H258-H261 | Start SOC in the low byte, end SOC in the high byte | None |
| GridBOSS H2102 | Bit 1 run without grid; unique | Other bits |
| GridBOSS H2103 | 0x3210: one nibble per port for shedding priority | Field width |

## Corrections to the library

| Register | Library | Observed |
|---|---|---|
| H68-H73 | Hour, minute, hour, minute, then two enable flags | Three packed start and end pairs. H72 = 21 on the FlexBOSS21 is shown as hour 21 of the third start time. |
| H26 | LSP bit flags only | Grid connect high voltage, raw / 10 (2520 is 252 V) |
| H176, H177 | W, no scale | raw / 10 in kW (120 is 12 kW) |
| H110 bit 5 | Unknown | Set. Low bit of the CT sample ratio in the vendor table |
| H179 bit 3 | `FUNC_BAT_WAKEUP_EN` in the register definitions, `FUNC_PV_SELL_TO_GRID_EN` in the parameter table | `FUNC_PV_SELL_TO_GRID_EN` |
| GridBOSS I18-I25 | No cloud field | The cloud has `smartLoad1L1RmsCurr` to `smartLoad4L2RmsCurr`. Port 1 matches the local values; ports 2-4 had no local series to compare. |

H66, H74, H82, H103 and H202 also read as raw / 10. The library's descriptions already say so, but the scale field in each definition is 1.

## Differences from the vendor table

| Register | Vendor | Observed |
|---|---|---|
| H66, H74, H82, H103 | Percent | 0.1 kW |
| H101, H102 | Range 0-140 | 250 |
| H115, H134 | 0.01 Hz | 0.001 Hz (60040 is 60.04 Hz) |
| H176, H177 | W | 0.1 kW |
| I81, I82 | 0.01 A | 0.1 A (5000 is 500 A) |
| I98 | 0.01 A | 0.1 A, signed, in the local read. The cloud field uses 0.01 A. |
| I13, I14, I21, I22 | S and T phase voltages | Constants that are not voltages on these split-phase units |

## Unresolved

- **H601, H603 and H606** have their own portal names, but they fall inside the weekly forced-charge block (H556-H611) in the library layout. All of them read 0. In the FAAB-27 firmware they are only part of the weekly schedule; see [FIRMWARE.md](FIRMWARE.md).
- **Weekly schedules (H500-H723)** are all 0. The portal confirms the four block starts at H500, H556, H612 and H668, but not the layout inside them.
- **GridBOSS H2032-H2098** equal H253-H319 word for word. The portal names none of them.
- **GridBOSS I10 and I11** (grid current): the portal field is always 0 while the local value fits the leg power. Do not use the portal field as a check.
- **I15 and I23, I12 and I20, I16 and I170** have nearly the same values on a grid-tied unit, so matching by value cannot tell them apart.
- **Zero values.** Many registers read 0, which confirms the name but hides the scale.
- **Wide block reads can return false data.** One 127-word read showed nonzero words at H500-H507. Shorter reads returned 0, so those words were discarded.

## Privacy

Serial numbers, site and plant identifiers, account details and lifetime energy values are left out. H2-H6 and I115-I119 hold serial numbers and must be redacted in any raw capture.
