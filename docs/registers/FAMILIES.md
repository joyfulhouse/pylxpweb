# Do registers mean the same thing on every EG4 family?

This page compares the off-grid (6000XP, 12000XP) and LXP registers with the EG4 hybrids (12KPV, 18KPV, FlexBOSS).
The GridBOSS is separate, [below](#gridboss). One row per address is in [family-comparison.yaml](family-comparison.yaml); the grades are in [register-map.yaml](register-map.yaml).

- **Location: the rule holds for inverters.** No setting was found at a different address on another inverter family. Seven input addresses are reused for something else, and the 12000XP lacks 51 of the inputs.
- **Encoding: mostly, but not for power settings.** H66 and H177 use another unit on the 12000XP.
- **Meaning: not safe to assume.** Twelve addresses behave differently off-grid, including the charge stop and quick charge.
- **GridBOSS: the rule does not hold.** Treat it as its own device.

Much of the agreement rests on protocol tables. The EG4 and Lux Power tables share a template, so they can be wrong together: both call H74 a percent, and hybrids use 0.1 kW.

## Three questions, not one

- **Location:** is the same setting or reading at this address?
- **Encoding:** same width, packing, scale and unit?
- **Meaning:** does a value do or describe the same thing?

| Label | Meaning |
|---|---|
| supported | A live read, a setting change or a firmware trace from this family agrees with the hybrids. |
| documented | Both families have a source of their own and they agree. This family's source is its protocol table. |
| family-inferred | At least one of the two families has no source of its own. The hybrid decode is assumed. |
| open | The sources conflict or stop short. |
| differs | Evidence from this family contradicts the hybrids. |
| absent | A decoded firmware image of this family does not implement the address. |

## Inheritance rule

1. A register with no evidence of its own may take the hybrid **location**, labelled `family-inferred`. Its grade does not change.
2. **Encoding** may be inherited in the same way, except for power limits and percentages (H66, H74, H82, H103, H176, H177). Those need a reading from the family.
3. **Meaning** is never inherited for modes, bit fields, or anything that is written.
4. One reading or trace from the family replaces the label, in either direction.
5. Nothing is inherited to or from a GridBOSS.

No entry was raised because of this rule. The off-grid entries that did move up have their own evidence and are marked `owner-reported`.

## Off-grid conflicts

The grade is that of the off-grid claim. "Trace" is a published static trace of the ceaa-0709 (12000XP) or CCAA (6000XP) image.

| Register | Hybrids | Off-grid | What differs | Off-grid grade |
|---|---|---|---|---|
| I21, I22 | A DSP word, meaning unknown | A different composite word | All three | vendor-documented (trace) |
| I123 | Generator power | Seconds counter | All three | vendor-documented (trace, live reads agree) |
| I124-I126 | Generator energy | Status words | All three | vendor-documented (trace) |
| I131 | Directional power | L1 apparent power | All three | vendor-documented (trace, live reads agree) |
| I132 | Event counter | L2 apparent power | All three | vendor-documented (trace, live reads agree) |
| I25 | Calculated from volts and amps | Measured | Meaning | vendor-documented (trace) |
| H66 | 0.1 kW steps | Raw 100 shows as 100, and more is refused; fits percent | Encoding | vendor-documented |
| H177 | 0.1 kW steps | 1 W steps: raw 15000 | Encoding | vendor-documented |
| H21 bit 7 | Turns AC charging on | Stored, not used | Meaning | vendor-documented (trace) |
| H67, H161 | H67 stops AC charging, H161 is inert | H161 stops it, H67 is not used | Meaning | H161 vendor-documented (trace); H67 vendor-documented |
| H233, H234 | H233 bit 0 starts quick charge, H234 is the duration | H234 alone starts it on a 6000XP; the 12000XP rejects H233 | Meaning; H233 absent | H234 owner-reported (6000XP) |

Not settled:

- **H22:** the scale agrees, but 12000XP units show 6.5 V where the table allows 90-500 V.
- **H74, H82, H103:** off-grid units read 0. Their table says percent.
- **H176:** raw 240 on one 12000XP, 2400 on another's portal.
- **H115, H134:** 0.01 Hz in the off-grid table, 0.001 Hz on hybrids. A 12000XP reads 0.
- **I14:** 2355.3 on a 12000XP, twice, 65 days apart. Unknown on hybrids too.
- **H20:** no mode change is on record for an off-grid unit.

## LXP

LXP agrees with the hybrids wherever both have a table, and none of the three LXP portal dumps moves a key. There is little live evidence, so nearly all of this is `documented` only. One conflict is known: H20 on an LXP-LB-BR has 0x02 in the high byte ([H20](REGISTERS.md#h20)). H66, H74, H82, H115, H134, H176, H177, I81, I82 and I98 have another scale in the LXP table than the hybrids use. Hybrids have the same wrong table text for several of these, so the LXP scale is open. For H103 one LXP-LB reading fits the hybrid scale.

## GridBOSS

A GridBOSS shares the serial number, firmware, clock and communication registers, but not the rest.

- **Holding:** its portal dumps have keys at 199 addresses that hybrids also use. At 41 of them the GridBOSS has settings of its own: 20, 224-228, 230-233, 236-240, 243-260 and 267-274. Generator cool-down time is H227 there and H237 on a hybrid.
- **The other shared labels prove little.** The portal prints the inverter's names for a GridBOSS too, mostly with the value 0.
- **Input:** the library defines 74 addresses for both devices, and none has the same name.

## Evidence and limits

- **Portal dumps (9 inverters, 4 GridBOSS):** no key moves between inverter families. The portal decodes them with one shared table, so this shows what the portal assumes, not what the device does. It counts for nothing on its own here.
- **Raw words against portal values:** 44 holding words read from one 12000XP ([eg4_web_monitor #659](https://github.com/joyfulhouse/eg4_web_monitor/issues/659)) match another 12000XP's portal values at the hybrid scale. This is the best off-grid evidence for settings.
- **Live sweep:** one 12000XP compared with the portal ([#196](https://github.com/joyfulhouse/eg4_web_monitor/issues/196)).
- **Firmware:** FAAB-27 for hybrids, ceaa-0709 and one CCAA image for off-grid. No LXP or GridBOSS image has been compared, and no published trace covers the 6000XP inputs.
- **Battery block (B5000 and up):** no off-grid reading could be tied to it.

## Counts

Addresses are counted once, at the start of a multi-word value.

<!-- families -->

**EG4_OFFGRID against EG4_HYBRID**

| Space | Axis | supported | documented | family-inferred | open | differs | absent | Shared |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| inverter holding | location | 52 | 152 | 43 | 0 | 0 | 1 | 248 |
| inverter holding | encoding | 49 | 146 | 43 | 7 | 2 | 1 | 248 |
| inverter holding | meaning | 1 | 184 | 55 | 3 | 4 | 1 | 248 |
| inverter input | location | 18 | 74 | 42 | 2 | 7 | 51 | 194 |
| inverter input | encoding | 18 | 74 | 42 | 2 | 7 | 51 | 194 |
| inverter input | meaning | 17 | 57 | 59 | 2 | 8 | 51 | 194 |
| battery input | location | 0 | 0 | 18 | 0 | 0 | 0 | 18 |
| battery input | encoding | 0 | 0 | 18 | 0 | 0 | 0 | 18 |
| battery input | meaning | 0 | 0 | 18 | 0 | 0 | 0 | 18 |

**LXP against EG4_HYBRID**

| Space | Axis | supported | documented | family-inferred | open | differs | absent | Shared |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| inverter holding | location | 2 | 205 | 52 | 0 | 0 | 0 | 259 |
| inverter holding | encoding | 1 | 198 | 52 | 7 | 1 | 0 | 259 |
| inverter holding | meaning | 1 | 198 | 60 | 0 | 0 | 0 | 259 |
| inverter input | location | 0 | 94 | 95 | 0 | 0 | 0 | 189 |
| inverter input | encoding | 0 | 91 | 95 | 3 | 0 | 0 | 189 |
| inverter input | meaning | 0 | 77 | 112 | 0 | 0 | 0 | 189 |
| battery input | location | 0 | 0 | 18 | 0 | 0 | 0 | 18 |
| battery input | encoding | 0 | 0 | 18 | 0 | 0 | 0 | 18 |
| battery input | meaning | 0 | 0 | 18 | 0 | 0 | 0 | 18 |

Entries graded below the hybrid one although nothing contradicts them:

| Family | What backs the location | Count | Addresses |
|---|---|---:|---|
| EG4_OFFGRID | supported | 59 | H 23-25, 27-36, 38, 40, 42-45, 60, 63-65, 68, 91, 99-101, 107, 109-110, 144, 158-160, 169, 179, 204, 213-214, 220-223, 227-229; I 4, 11-12, 20, 24, 81-82, 98, 129-130, 153, 170 |
| EG4_OFFGRID | documented | 160 | H 7-8, 12-16, 26, 37, 39, 41, 46-53, 55-59, 61-62, 69-73, 75-81, 83-90, 96-97, 102, 105-106, 108, 112-113, 116, 118-120, 124-125, 135-137, 145-146, 148-157, 162-168, 181-191, 193-198, 201-203, 205-208, 215-219, 224, 226; I 0-3, 7-10, 15-17, 19, 23, 26-29, 33-34, 36-40, 42, 50, 52, 56, 58, 60, 62, 64-67, 69, 83, 95-97, 101-104, 106, 121-122 |
| EG4_OFFGRID | family-inferred | 45 | H 0-2, 19, 54, 122, 178, 230, 232, 237, 244-254, 256-260, 500, 556, 612, 668; I 210, 232; B 5003-5005, 5008-5017 |
| LXP | supported | 1 | H 103 |
| LXP | documented | 230 | H 7-8, 12-16, 19, 21-65, 67-73, 75-81, 83-91, 96-97, 99-102, 105-110, 112-113, 116, 118-120, 124-125, 135-137, 144-146, 148-169, 179, 181-191, 193-198, 201-208, 213-224, 227-228, 230, 232-233, 237; I 0-4, 7-12, 15-17, 19-20, 23-24, 26-30, 33-34, 36-40, 42, 44, 50, 52, 56, 58, 60, 62, 64-67, 69, 83, 95-97, 101-104, 106, 114, 121-123, 129-130, 153, 170-172 |
| LXP | family-inferred | 53 | H 0-2, 121-122, 178, 226, 229, 238-240, 244-254, 256-260, 268-274, 500, 556, 612, 668; I 210, 232; B 5003-5005, 5008-5017 |

<!-- /families -->

## Rebuilding

`uv run python scripts/compare_register_families.py` rebuilds the YAML and the tables above; `--check` reports whether they are current. Judgements that need a person are in `JUDGED` in that script.
