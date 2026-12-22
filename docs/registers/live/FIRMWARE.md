# Firmware findings for H20 and other packed registers

Static analysis of one downloaded firmware image, done on 2026-12-21. Nothing was executed, emulated or flashed, and no inverter or dongle was contacted.

## Main results

- **H20 on FAAB-27 is a whole-word enum from 0 to 7.** A write is rejected if the full 16-bit value is 8 or more, so 512 is refused. The high byte is not masked or ignored.
- **The high byte of H20 always reads 0 on FAAB-27.** The setting is stored as one byte, and the reply fills in a zero high byte.
- **The BR question is still open.** No EAAB image is on the portal, so 512 on LXP-LB-BR (EAAB-2A2B) could not be checked. This FAAB code cannot return that value. If the 512 reading is accurate, the EAAB code or its data path must differ.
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

The checks are **firmware-confirmed**. The meanings follow from them and match the Home Assistant option list, including the live value 4 (PV1 & PV2) on the FlexBOSS21. No code that reads the flag was found, so its effect is unknown. The vendor's note "0-4, 12K hybrid 0-7" was not visible as a model check: this image accepts 0-7 without testing the model.

### What this says about 512 on LXP-LB-BR

| Explanation | On FAAB-27 |
|---|---|
| Firmware ignores the high byte | No. It rejects the write. |
| Firmware masks the high byte | No |
| High byte has its own meaning | No. It is never stored. |
| EAAB stores or reports H20 differently | Not testable without an EAAB image |

512 is also the value 2 with its bytes swapped. This image does keep a byte-swapped copy of H20 for another register window, but nothing links that to EAAB, so it is only an idea to test.

For the library: FAAB-27 does not need a low-byte mask on H20, because the high byte is always 0. Whether a mask is right on EAAB is still unknown.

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

## Limits

- One image, one family. The DSP images were not analysed.
- Disassembled with Capstone; no decompiler was available. Pseudo-code is hand-written from the disassembly.
- Searches for uses of a RAM address follow literal addresses through registers. They can miss computed pointers, so "no reader found" is not proof that none exists.
- The firmware image and disassembly are vendor property and are not in this repository.
