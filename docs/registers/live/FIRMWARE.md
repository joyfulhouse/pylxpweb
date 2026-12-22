# Firmware findings for H20 and other packed registers

Static analysis of downloaded firmware images: FAAB-27 on 2026-12-21, and three other families on 2026-12-22 (see [Other families](#other-families)). The other sections are about FAAB-27. Nothing was executed, emulated or flashed, and no inverter or dongle was contacted.

## Main results

- **H20 on FAAB-27 is a whole-word enum from 0 to 7.** A write is rejected if the full 16-bit value is 8 or more, so 512 is refused. The high byte is not masked or ignored.
- **The high byte of H20 always reads 0 on FAAB-27.** The setting is stored as one byte, and the reply fills in a zero high byte.
- **512 on LXP-LB-BR is partly explained.** On 2026-12-22 an owner set all eight modes in the portal and read 0x0200-0x0207 locally ([eg4_web_monitor#798](https://github.com/joyfulhouse/eg4_web_monitor/issues/798), firmware EAAB-2A2B). So on that site the low byte is the mode, and 512 is mode 0. The constant 0x02 in the high byte is unexplained: FAAB-27 cannot return it, and no EAAB image is on the portal.
- **On the 12000XP and 6000XP, H20 has the same address but other meanings.** They accept only 0-4, and the 12000XP's own menu calls 0 "DC source input", not "no PV". See [Other families](#other-families).
- H19, H68-H73, H110, H113, H115/H134, H179 and the weekly schedules (H500-H723) gained firmware evidence. See the table below.

## Image

| | |
|---|---|
| Requested | EAAB-2A2B (LXP-LB-BR) and FAAB-2A2B App: **neither is listed on the portal** |
| Analysed | `FAAB-27xx_20260330_App.hex`, portal record 252, device type `LXP_LB_8_12K` |
| Version | FAAB, 0x27 (the 18KPV observed in this directory runs fAAB-2727) |
| Size | 351,646 bytes of data |
| SHA-256 of the data | `db8908362a9843fb9610b90dc753878c93526602108cbf023d6eea41993f2aa8` |
| Type | Arm Cortex-M Thumb-2 communications firmware, load address 0x08010000 |

The results apply to this image. FAAB-2A may differ.

The image has gaps between its segments. Addresses here are true load addresses. Notes that treat the data as one continuous block give lower addresses for anything after 0x08013900.

Segments (address, length): 0x08010000 0x3900; 0x08014800 0x1B6BC; 0x08031800 0xCF00; 0x0803F000 0x29EDE; 0x0807BFFC 0x4.

## Grades

- **firmware-confirmed**: the check, mask or store is unambiguous in this image.
- **firmware-suggested**: the code fits, but a step is missing or the meaning is inferred.

Both grades describe this image only. They do not show how other firmware behaves.

## Code paths

| Address | Role |
|---|---|
| 0x0804212C | Request dispatcher, for RS485 and dongle frames |
| 0x08042510 | Holding read (function 3), RS485 |
| 0x08042C58 | Holding read (function 3), dongle |
| 0x0805E73C | Builds the holding register values for both readers |
| 0x08044440 | Holding write: function 6 on both routes, function 16 on RS485, and function 0x16 |
| 0x08043468 | Function 16 on the dongle route; accepts fixed block starts only |
| 0x0804D00E | Default case of the writer: unknown register, return an error |

The writer picks a handler by subtracting from the register number. Following that chain gives the handler of each register. As a cross-check, the bytes written by a handler were compared with the bytes read back for the same register. They share a storage location for every comparable register from H0 to H136, including H20. Beyond that the reader branches and the simple trace drifts, so no read-back claims are made there.

## H20

**firmware-confirmed** for the write check, storage and read-back. Write handler at 0x08045D8C:

```c
if (value >= 8) error = 1;          // full 16-bit value, unsigned
else {
    cfg[0x18] = (uint8_t)value;     // 0x2000D4A0
    pv_mode_flag = 2;               // 0x2000EC5F
    dirty |= 1;                     // request to save
}
```

Read-back at 0x0805E9D2:

```c
v = cfg[0x18];                      // one byte, zero-extended
reply[n++] = v; reply[n++] = v >> 8;   // always 0
```

Other uses of the byte:

- Default value 0 (0x0802616C).
- A second write path at 0x0803948E, for a byte-swapped register window, applies the same limit of 8.
- The dongle's function 16 handler has no case for H20, so it returns an error. Function 6 works.
- The byte is copied into a 40-byte frame at 0x2000E034 (0x08051F88). The destination is probably the power-stage DSP (**firmware-suggested**).
- The settings block is saved and loaded as a whole with a checksum. A loaded byte is not range-checked again, but its high byte still reads 0.

### Meaning of the values

The function at 0x0804FC84 compares the three PV voltages (input registers 1-3) with 140.0 V. It then sets a flag when a string that the mode excludes has voltage.

| H20 | Flag is set when voltage is present on | Meaning |
|---:|---|---|
| 0 | Always | No PV |
| 1 | PV2 or PV3 | PV1 only |
| 2 | PV1 or PV3 | PV2 only |
| 3 | PV1 or PV2 | PV3 only |
| 4 | PV3 | PV1 and PV2 |
| 5 | PV2 | PV1 and PV3 |
| 6 | PV1 | PV2 and PV3 |
| 7 | Never | All three |

A live test on fAAB-2727 stored and read back every value from 1 to 7; see [LIVE-WRITES.md](LIVE-WRITES.md).

The checks are **firmware-confirmed**. The meanings follow from them and match the Home Assistant option list, including the live value 4 (PV1 & PV2) on the FlexBOSS21. No code that reads the flag was found, so its effect is unknown. This image accepts 0-7 without testing the model. The vendor's note "0-4, 12K hybrid 0-7" fits the other images: the XP firmware accepts only 0-4.

### What this says about 512 on LXP-LB-BR

| Explanation | On FAAB-27 |
|---|---|
| Firmware ignores the high byte | No. It rejects the write. |
| Firmware masks the high byte | No |
| High byte has its own meaning | No. It is never stored. |
| EAAB stores or reports H20 differently | Yes, by the owner's readings. The code could not be checked without an EAAB image. |

The owner's readings ([eg4_web_monitor#798](https://github.com/joyfulhouse/eg4_web_monitor/issues/798)) were 0x0200-0x0207 for modes 0-7, so the mode is in the low byte on that site. This also rules out a byte swap, which would have put the mode in the high byte. The cause of the 0x02 is not known.

For the library: FAAB-27 does not need a low-byte mask on H20, because the high byte is always 0. On the LXP-LB-BR site, the low byte gives the right mode for reads. What a write should do with the high byte there is not known.

## Other registers

All handlers below are in the writer at 0x08044440.

| Register | Finding | Grade |
|---|---|---|
| H19 | Read-back is `(machine << 13) \| (odm << 9) \| low`, where `low` is 0x2C or 0x0C depending on bit 3 of H1. ODM is written as 4 bits and machine type as 2 bits. This gives the live values 2092 and 10284. The write uses another layout (ODM in bits 0-3, machine in bits 4-5) and is protected by an extra check. | firmware-confirmed |
| H68, H73 | Hour in the low byte, must be below 24. Minute in the high byte, must be below 60. H69 reads back in the same layout. | firmware-confirmed |
| H110 | Stored as 16 bits. A normal write that changes bit 0 or bit 15 is refused while the status (input register 0) is 2 or more. Function 0x16 leaves those two bits unchanged. | firmware-confirmed |
| H110 bit 1 | Setting it clears H21 bit 15 (feed-in), H103 (feed-in limit) and H179 bit 3. While it is set, a normal write that turns on H21 bit 15 is refused. | firmware-confirmed |
| H113 | Read-back has two 2-bit fields: one in the low byte, one in the high byte. Live 257 is 1 and 1. Only 0-3 can be written, and only while the status is 0 or 1. Writing 0 clears the high-byte field. Writing 1-3 changes the low-byte field, but it is forced to 1 in some states. | firmware-confirmed |
| H115, H134 | Stored as sent, and also divided by 10 for internal use. The limits are above 50000 for H115 and up to 60000 for H134. With the live 60.04 Hz (raw 60040), the unit is 0.001 Hz, not the vendor's 0.01 Hz. | limits firmware-confirmed; unit firmware-suggested |
| H179 bit 3 | Cleared when H103 is 0. That fits `FUNC_PV_SELL_TO_GRID_EN`, not the library's `FUNC_BAT_WAKEUP_EN`. | firmware-suggested |
| H179 bits 9 and 10 | **Always stored equal.** Changing one of them (battery charge or discharge control, SOC or voltage) changes both. | firmware-confirmed |
| H226 | Stored as 16 bits, then bits 10, 11 and 12 are cleared on some ODM types and older versions. | firmware-confirmed |
| H500-H723 | Four groups of seven days, eight registers per day: two slots of (power and SOC, voltage, start, end). Power is the low byte and SOC the high byte; times use the H68 layout. A slot whose end is before its start is an error. | firmware-confirmed |
| H500-H555 | AC charge: the limits come from H158 and H160. | firmware-confirmed |
| H601, H603, H606 | No single-register handler, so function 6 returns an error. The addresses belong to the weekly schedule: day 6 slot 2 voltage, day 6 slot 2 end, and day 7 slot 1 start. | firmware-confirmed |

H179 bits 9 and 10 matter for Home Assistant, which offers two separate controls. On this firmware, changing one should also change the other. This was not tested on a device.

For H601, H603 and H606, the portal names (`HOLD_BATT_VOLT_SAMPLE_DISABLE`, `FUNC_FREQUENCY_SELF_ADAPTATION_EN`, `FUNC_BATTERY_WARNING_BUZZER_EN`) do not apply to this image.

Weekly schedule writes must be blocks of eight registers, with function 16, on the dongle route. The RS485 writer has no handler for H500-H723.

## Other families

The portal lists Arm communications images for these families. Each was analysed the same way.

| Family | Image | Record | SHA-256 of the data |
|---|---|---:|---|
| 12000XP (`SNA_US_12K`) | `ceaa-05xx_com_vE_250325.hex` | 188 | `d58088bd7a168dc238481116f5488920eca2f98fa99ed7293b08e264a0983d98` |
| 6000XP (`SNA_US_6000`) | `ccaa-xx15xx_260519.hex` | 262 | `12cc321a2772803cb9ddfeb51e44e043711b4f0c9505fd590cb35d0701c5144a` |
| GridBOSS (`POWER_HUB`) | `IAAB-16xx_20250925_APP_preENC.hex` | 195 | `39266b0b286c3c9e374e94a722280c7664bb8a1e260dcc3a67d1bccedbb4e235` |

The 12KPV and FlexBOSS18 have no image of their own: the portal's hybrid group (`LXP_LB_8_12K`) lists one App image, FAAB-27. Still no EAAB image. `CBAA-1E` (record 233) is only 33 KB and has no register table that I could find. `CCAA-xxxx15` (record 264) is a DSP image.

### H20: location, encoding and meaning

| | Hybrid (FAAB-27) | 12000XP | 6000XP | GridBOSS |
|---|---|---|---|---|
| Same location (H20 is PV input mode) | Yes | Yes | Yes | **No**: H20 is the smart port modes |
| Accepted values | 0-7 | 0-4 | 0-4 | 0-255, two bits per port |
| Stored as | One byte | One byte | One byte | One byte |
| High byte on read | Always 0 | Always 0 | Always 0 | Not traced |
| Default | 0 | 4 | 4 | - |
| Write handler | 0x08045D8C | 0x080346DA | 0x08039368 | 0x0800FD8C |
| Read | 0x0805E9D2 | 0x08032432 | 0x08036C88 | - |
| Grade | firmware-confirmed | firmware-confirmed | firmware-confirmed | firmware-confirmed |

The encoding is the same on all three inverter images: a plain number in one byte. All of them compare the full 16-bit value with their limit, so 512 is refused everywhere.

**The meaning is not the same.** The 12000XP image has its own menu text for this setting:

| H20 | Hybrid (FAAB-27) | 12000XP menu |
|---:|---|---|
| 0 | No PV | DC source input |
| 1 | PV1 | NULL (unused) |
| 2 | PV2 | NULL (unused) |
| 3 | PV3 | Same for 2 MPPTs |
| 4 | PV1 and PV2 | PV1,PV2,independent |
| 5-7 | PV1+PV3, PV2+PV3, all | Rejected |

- 12000XP: **firmware-confirmed** as the menu text for H20 (evidence below).
- 6000XP: **firmware-suggested**. The image has no such table or other menu text, but its limit and the correction below are the same as on the 12000XP.
- FAAB-27 has no menu text either. Its meanings come from the PV voltage check above.

How the 12000XP table is tied to H20:

| Step | Address | Finding |
|---|---|---|
| Modbus write | 0x080346DA | Stores H20 in the byte at 0x2000986C |
| Menu handler | 0x08008488 | Loads the same byte as the current value and passes descriptor 0x0803D864: five entries of 20 characters at 0x0802DFB4 |
| Menu drawing | 0x08006F50 | Text address is `base + 20 * value` if `value < 5`, so entry 0 belongs to value 0 |
| Menu save | 0x08008408 | Writes the chosen index back to 0x2000986C |
| Menu title | 0x08005970 | Points to "PV Input Mode: " (0x0803CFA8) |

No direct pointer to the menu handler was found, so how the menu installs it was not traced.

What the XP images do with each value:

| Value | Behaviour | Grade |
|---|---|---|
| 0, 3, 4 | Accepted, stored and kept | firmware-confirmed |
| 1, 2 | Accepted and stored, but a settings check (0x080132C0 and 0x08015B4C) replaces them with 4 | firmware-confirmed |
| 5 and above | Refused with an error; nothing is stored | firmware-confirmed |

The settings check probably runs at start-up or when settings are loaded (on the 12000XP it is called from 0x08013FAE; **firmware-suggested**). Until then, a value of 1 or 2 reads back as written.

Both XP images also copy the byte into an outgoing frame (0x08024F12 and 0x08029596), probably to the power-stage DSP (**firmware-suggested**). What the DSP does with each value, including how the MPPTs run at 0, is not known.

### Main blocks

| Block | 12000XP and 6000XP compared with FAAB-27 | Grade |
|---|---|---|
| Holding H0-H21, H64, H65, H68-H73, H110, H113 | Same addresses. Model word (H0-H1), serial (H2-H6), address (H15), device type (H19), function word (H21), hour and minute format (H68-H73). | firmware-confirmed for H15, H20, H64, H65, H68-H73; firmware-suggested for the rest |
| Holding, gaps | The XP images have no write handler for some hybrid registers: H16, H22, H67, H115-H118 and H134-H136. H16 and H22 can still be read. | firmware-confirmed |
| Input I0-I2, I4, I5, I12, I15, I20, I23, I96, I115-I119 | Consistent with the library's addresses. I115-I119 read the same serial number as H2-H6. I3 (PV3 voltage) is a constant 0 on the 12000XP. | firmware-suggested |

As a control, the range limits in the write handlers were compared at the same address and at shifted addresses. At the same address, 22 of 60 comparable 12000XP registers share a limit with FAAB, 34 of 80 on the 6000XP and 111 of 149 on the GridBOSS. Shifting the map by one register lowers this to 14-18%, 21-26% and 30-33%. So the holding maps line up, but on the XP many limits differ (for example 384-570 instead of 400-570 for H158, because the scales or voltage ranges differ).

Portal scans already in `docs/inverters/` name H20 `HOLD_PV_INPUT_MODE` on the 12KPV, 18KPV, FlexBOSS18, FlexBOSS21, LXP-EU 12K, LXP-US 8-10K and 12000XP.

### What this means for the code

- Register locations can be shared between these inverter families. The GridBOSS is the exception for H20.
- Limits and labels cannot. `eg4_web_monitor` uses one list of eight labels for every model. On a 12000XP, "NO PV" would show for "DC source input" and "PV3" for "Same for 2 MPPTs". Choosing "PV1" or "PV2" would seem to work and later turn into 4, and "PV1 & PV3" and higher would be refused.
- On XP models, the values the firmware keeps are 0 (DC source input), 3 (same for 2 MPPTs) and 4 (PV1 and PV2 independent). No XP was tested live.
- On the LXP-LB-BR site in #798, the low byte of H20 is the mode. The 0x02 in the high byte is unexplained: none of the three inverter images can store it or return it.

## Limits

- One image per family. The DSP images were not analysed.
- Disassembled with Capstone; no decompiler was available. Pseudo-code is hand-written from the disassembly.
- Searches for uses of a RAM address follow literal addresses through registers. They can miss computed pointers, so "no reader found" is not proof that none exists.
- The firmware image and disassembly are vendor property and are not in this repository.
