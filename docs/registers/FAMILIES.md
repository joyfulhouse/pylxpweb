# Do registers mean the same thing on every EG4 family?

This page compares the off-grid (6000XP, 12000XP, SNA) and LXP registers with the EG4 hybrids (12KPV, 18KPV, FlexBOSS).
The GridBOSS is separate, [below](#gridboss). One row per address is in [family-comparison.yaml](family-comparison.yaml); the grades are in [register-map.yaml](register-map.yaml).

- **Location: the rule holds for inverters.** No setting was found at a different address on another inverter family. The nearest case is the AC charge stop: H67 on hybrids, H161 off-grid, although both maps list both addresses. Seven input addresses are reused for something else, and the 12000XP lacks 51 of the inputs, including the load energy counters.
- **Encoding: mostly, but not for power and frequency limits.** H66 and H177 use another unit on a 12000XP and an SNA PRO-EU. H115 and H134 do on the SNA PRO-EU.
- **Meaning: not safe to assume.** Fourteen addresses behave differently off-grid, including PV input mode (H20), the charge stop and quick charge.
- **GridBOSS: the rule does not hold.** Treat it as its own device.

"Off-grid" is not one device either. The 12000XP (CEAA firmware), 6000XP (CCAA) and SNA PRO-EU (CHAA, a Luxpower model) differ from each other in H67 and H233.

Much of the other agreement rests on protocol tables. The EG4 and Lux Power tables share a template, so they can be wrong together: both call H74 a percent, and hybrids use 0.1 kW.

## Three questions, not one

- **Location:** is the same setting or reading at this address?
- **Encoding:** same width, packing, scale and unit?
- **Meaning:** does a value do or describe the same thing?

| Label | Meaning |
|---|---|
| supported | Evidence from this family agrees with the hybrids: a nonzero reading with a second source that is not computed from it, a setting change, or a firmware trace. `seen_on` names the models. |
| documented | Both families have a source of their own and they agree. This family's source is its protocol table. |
| family-inferred | At least one of the two families has no source of its own, or, for the meaning of modes and bit fields, only the names were compared. The hybrid decode is assumed. |
| open | The sources conflict or stop short. |
| differs | Evidence from this family contradicts the hybrids. |
| absent | A decoded firmware image of this family does not implement the address. |

## Inheritance rule (v4 baseline + overlay policy)

1. **Baseline inheritance:** Inverter positions, encodings, meanings, and reviewed `ROUTINE` operations inherit from the canonical inverter baseline (covering both FC04 input and FC03/FC06 holding registers). Record inherited research claims as `family-inferred` where appropriate — inheritance never raises a research evidence grade.
2. **Targeted overlays:** Apply any proven difference to the exact property it changes. A unit/scale override (`H66`, `H177`, `H115`, `H134`, `I81`/`I82`/`I98`) leaves location intact; an absent write handler leaves a reader intact; a repurposed address (`I21`, `I22`, `I123`–`I126`, `I131`, `I132`) masks its baseline meaning on that overlay only.
3. **Granular writability:** Keeping an honest research grade (`family-inferred` / `vendor-documented`) never by itself forbids a reviewed `ROUTINE` baseline write. Restrict or refuse a write only where concrete evidence shows a conflict, disputed unit/enum (`H20`, `H66` on off-grid), absent handler (`H233` on `CEAA`), or a danger-list side effect (`H11`, `H112`, `H0`, `H90`/`H91`, `H225`).
4. **Scoped conflicts:** A conflict or absence on one firmware line (`CEAA`, `CCAA`, `CHAA`, `EAAB`, `FAAB`) constrains matching devices and indistinguishable candidates for *that specific register* — never neighboring registers or unrelated controls.
5. **Evidence updates:** Replace a label in either direction with a firmware trace, a corroborated nonzero reading, or an owner before/after/restore capture (e.g. `eg4_web_monitor#893`). Evidence covers the firmware line and type code unless a report shows a version-specific difference.
6. **Separate device kinds:** Nothing is inherited to or from a MID device (EG4 GridBOSS / Luxpower PowerHub, `H19 == 50` / `deviceType == 9`). Batteries use their own separate register schema.

No entry was raised because of this rule. The off-grid entries that did move up have their own evidence and are marked `owner-reported`.

## Off-grid conflicts

The grade is that of the off-grid claim. "Trace" is a published static trace of a 12000XP (ceaa-0709 or CEAA-05) or 6000XP (CCAA) image.

| Register | Hybrids | Off-grid | What differs | Off-grid grade |
|---|---|---|---|---|
| I21, I22 | A DSP word, meaning unknown | A different composite word | All three | vendor-documented (trace) |
| I123 | Generator power | Seconds counter | All three | vendor-documented (trace, live reads agree) |
| I124-I126 | Generator energy | Status words | All three | vendor-documented (trace) |
| I131 | Directional power | L1 apparent power | All three | vendor-documented (trace, live reads agree) |
| I132 | Event counter | L2 apparent power | All three | vendor-documented (trace, live reads agree) |
| I25 | Calculated from volts and amps | Measured | Meaning | vendor-documented (trace) |
| I171, I172-I173 | Load energy, today and lifetime | Not in the 12000XP image. A 12000XP reads 0 while its portal shows 5259.4 kWh of total usage, so a reader gets a zero and no error ([#818](https://github.com/joyfulhouse/eg4_web_monitor/issues/818)) | Absent | vendor-documented |
| H20 | PV input mode, 0-7 | Same address and one-byte format, but 0-4. On the 12000XP, 0 is "DC source input", 3 "Same for 2 MPPTs" and 4 "PV1,PV2,independent"; 1 and 2 are unused and become 4. The 6000XP has the same limits; its names are only suggested | Meaning | vendor-documented (trace) |
| H66 | 0.1 kW steps | Raw 100 shows as 100 on an SNA PRO-EU. The portals of two 12000XPs show 100 as well, which cannot be kW on a 12 or 15 kW unit, and others read raw 100. The XP images refuse more. Fits percent, but no charge power was measured ([#817](https://github.com/joyfulhouse/eg4_web_monitor/issues/817)) | Encoding | vendor-documented |
| H115, H134 | 0.001 Hz steps | 0.01 Hz steps on an SNA PRO-EU: raw 5020 and 4980 at 50 Hz. A 12000XP reads 0, and the CEAA-05 and CCAA-xx15 images have no write handler | Encoding | vendor-documented |
| H177 | 0.1 kW steps | 1 W steps: raw 7370 shows as 7370 on an SNA PRO-EU; a 12000XP reads raw 15000, and two 12000XP portals show 5000 ([dump](../inverters/SNA12KUS_52XXXXXX68.md)) and 10000 ([#289](https://github.com/joyfulhouse/eg4_web_monitor/issues/289)) | Encoding | vendor-documented |
| H0 bits 5-7 | Power rating code | Same bits, but code 6 is another rating | Meaning | inferred |
| H21 bit 7 | Turns AC charging on, according to the portal; not traced | Stored, not used | Meaning | vendor-documented (trace) |
| H67, H161 | H67 stops AC charging, H161 is inert | H161 stops it. H67 is 0 on the 12000XP and a copy of H161 on the SNA PRO-EU | Meaning | H161 vendor-documented (trace); H67 vendor-documented |
| H233, H234 | H233 bit 0 starts quick charge and H234 sets its length, both tested on a FlexBOSS21 ([#229](https://github.com/joyfulhouse/pylxpweb/pull/229)); an 18KPV shows the same two registers at work ([#251](https://github.com/joyfulhouse/eg4_web_monitor/issues/251)) | H234 alone starts it on a 6000XP. The 12000XP image rejects H233 | Meaning; H233 absent | H234 owner-reported (6000XP) |

Not settled:

- **H11:** the tables put "inverter reboot" at bit 5 on the 6000XP and bit 7 on the 18KPV, where bit 5 is a BMS charge switch. Neither was tested. Do not offer a reboot bit on any model.
- **H16, H22, H67, H115-H118, H134-H136:** the XP images have no write handler for these. H16 and H22 can still be read. An SNA PRO-EU reads 4990 in H135, which is 49.90 Hz at the hybrid scale, and 5 in H136, which nothing decodes. H116-H118 read 0 there and on a 12000XP.
- **H22:** the scale agrees and an SNA PRO-EU has 80 V, but 12000XP units show 6.5 V where the table allows 90-500 V.
- **H74, H82, H103:** off-grid units read 0. Their table says percent.
- **H176:** 0.1 kW on the SNA PRO-EU, as on hybrids. On 12000XPs, raw 240 and a portal value of 24 ([#289](https://github.com/joyfulhouse/eg4_web_monitor/issues/289)) fit that, but another portal shows 2400 ([dump](../inverters/SNA12KUS_52XXXXXX68.md)). That unit has older firmware (ceaa-0507, the others 0709), which may explain it.
- **H120:** the fields match, but the SNA PRO-EU has AC charge type 5 and hybrids go to 3.
- **H110, H179:** one bit of each was seen to agree on a 12000XP (15 and 11). Other bits have other names in the tables.
- **H136, H193:** the hybrid portal shows 1 / raw, the tables say %Pm/Hz.
- **H230-H232:** the 12000XP trace says they are not implemented; the portal has names for them.
- **I193, I194:** grid leg voltages on a 12000XP. The tested hybrids read 0.
- **I14:** 2355.3 on a 12000XP, twice, 65 days apart. On two 15 kW units it reads 2355.3 and 614.5 ([#730](https://github.com/joyfulhouse/eg4_web_monitor/issues/730)). Unknown on hybrids too.
- **I13:** 0 on a 12000XP, unknown on hybrids.
- **H20:** what each mode does to the PV inputs is not known, and no XP was tested live.

## LXP

LXP names and addresses agree with the hybrids wherever both have a table, and the portal dumps do not show a key moving. There is little live evidence, so nearly all of this is `documented` only.

- **Type code 2060:** the FAAB-2A2B portal data labels the unit LXP-LB-EU 12K; the owner identifies it as a US EG4 18kPV. The live dump has three PV inputs and split-phase readings at I127-I130. Input values decode with the LXP map. The capture does not establish new meanings for input addresses above I232; many I233-I299 values match holding registers at the same addresses.
- The portal labels this unit **LXP-LB-EU 12K**, while its owner identifies it as an **EG4 18kPV**. The portal's `powerRatingText` is **16kW** and `HOLD_MODEL_powerRating` is 8. pylxpweb reports 16 kW for this code and rating value; the model labels conflict.

- **Scales that match the hybrids, not the LXP table:** H74, H103, H115, H134, H176 and H177. An LXP-EU 12K portal and raw words from the same model ([#668](https://github.com/joyfulhouse/eg4_web_monitor/issues/668)) agree: H177 shows 12 for raw 120, H176 6553.5 for raw 65535, and H115 50.25 for raw 50250. An LXP-LB 10K gives the same scale for H115, H134, H176 and H177 ([#603](https://github.com/joyfulhouse/eg4_web_monitor/issues/603)). The portal values and the raw words were not read at the same time.
- **LXP is not uniform:** an LXP 3.6K reads 100 in H66, H74, H82 and H103 ([#767](https://github.com/joyfulhouse/eg4_web_monitor/issues/767)), which fits percent, as in the LXP table.
- **Open:** H66 and H82. Two LXP-EU 12K portals show 5.5 for H66, which fits kW, but no raw word goes with that value. For H82 an LXP-LB 10K shows 10 in a dump and reads raw 100 later, but the same unit's H74 had changed in between, so the pair proves little. I81, I82 and I98 also have another scale in the LXP table than the hybrids use.
- **H20:** on two LXP-LB-BR units with EAAB-2A2B the high byte is 0x02. On EAAB-2728 it was 0. The low byte is the mode ([H20](REGISTERS.md#h20)).
- **Quick charge:** on an LXP-LB, H233 bit 0 starts it and H234 holds the minutes, as on hybrids.

## GridBOSS

A GridBOSS shares the serial number, firmware, clock and communication registers, but from H224 up it has its own settings, and at H20 too.
These are the holding addresses where a GridBOSS has a portal key of its own and the hybrid map has a different entry:

<!-- gridboss -->

51 addresses: 20, 224-242, 244-254, 256-261, 264, 268-280.

<!-- /gridboss -->

- **Examples:** H20 is the smart port modes, two bits per port (confirmed in the IAAB-16 image). H229 holds the smart port enable bits; on hybrids it is the offline timeout. H227 is the generator cool-down time, which hybrids have at H237. H234 is a smart load start voltage; on hybrids it is quick-charge minutes.
- **The lower addresses line up but prove little.** Portal dumps name 176 addresses on both devices, and the portal prints the inverter's names for a GridBOSS too, mostly with the value 0. In the IAAB-16 image 111 of 149 comparable registers have the same write limits as FAAB-27 (30-33 % when shifted by one), so the code is probably inherited. That does not show that the settings do anything.
- **Input:** the library defines 74 addresses for both devices, and none has the same name.

## Evidence and limits

- **Portal dumps (9 inverters, 4 GridBOSS):** no key moves between inverter families. The portal uses one shared list of names, so this shows what the portal assumes, not what the device does. It names H233 on a 12000XP, which rejects it. It counts for nothing on its own here.
- **Raw words with the same unit's portal values:** H0-H255 from one SNA PRO-EU, published by its owner ([eg4_web_monitor #760](https://github.com/joyfulhouse/eg4_web_monitor/issues/760)). 69 words match at the hybrid scale. The match proves the address. The scale comes from the portal's own decoder, so it is only as good as that. It is a Luxpower model, so it is no proof for the 6000XP or 12000XP; the addresses that rest on it alone are listed under [Counts](#counts).
- **Raw words of one 12000XP against another's portal values:** 44 match at the hybrid scale ([#659](https://github.com/joyfulhouse/eg4_web_monitor/issues/659)). Many are factory defaults.
- **Live sweep:** another 12000XP compared with the portal ([#196](https://github.com/joyfulhouse/eg4_web_monitor/issues/196)).
- **Firmware, holding registers:** [FIRMWARE.md in #454](https://github.com/joyfulhouse/pylxpweb/blob/f634bdfde672148efedb9ddfd77592e66db04430/docs/registers/live/FIRMWARE.md#other-families) compares one image per family: FAAB-27, CEAA-05 (12000XP), CCAA-xx15 (6000XP) and IAAB-16 (GridBOSS). H15, H20, H64, H65 and H68-H73 are at the same address on the XP images (firmware-confirmed), the rest of H0-H21, H110 and H113 probably too (firmware-suggested, so not counted as `supported`).
- **Firmware, control check:** at the same address, 22 of 60 comparable 12000XP registers and 34 of 80 on the 6000XP have the same write limits as FAAB-27. With the map shifted by one register this falls to 14-18 % and 21-26 %. So the maps line up, but most limits differ.
- **Firmware, inputs:** the full list of inputs in ceaa-0709 is known, but only some were traced to a meaning. For the 6000XP only 121-126, 153 and 170 were traced in detail. There, I123-I126 are built like the 12000XP words, but no seconds counter was found behind I123.
- **Not covered:** no LXP image was available. The live and firmware evidence for hybrids is FAAB on an 18KPV and a FlexBOSS21; the 12KPV is known only from a portal dump of a unit with EAAB-2525.
- **Battery block (B5000 and up):** only the module voltage was seen, on a 6000XP.
- **Grades:** the SNA PRO-EU matches could move many off-grid settings from `vendor-documented` to `cloud-correlated`. They have not been moved, because that unit is not an EG4 model.

## Counts

Addresses are counted once, at the start of a multi-word value.

<!-- families -->

**EG4_OFFGRID against EG4_HYBRID**

| Space | Axis | supported | documented | family-inferred | open | differs | absent | Shared |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| inverter holding | location | 103 | 102 | 35 | 7 | 0 | 1 | 248 |
| inverter holding | encoding | 85 | 110 | 26 | 22 | 4 | 1 | 248 |
| inverter holding | meaning | 1 | 177 | 50 | 13 | 6 | 1 | 248 |
| inverter input | location | 21 | 69 | 42 | 4 | 7 | 51 | 194 |
| inverter input | encoding | 19 | 71 | 42 | 4 | 7 | 51 | 194 |
| inverter input | meaning | 20 | 52 | 59 | 4 | 8 | 51 | 194 |
| battery input | location | 1 | 0 | 17 | 0 | 0 | 0 | 18 |
| battery input | encoding | 1 | 0 | 17 | 0 | 0 | 0 | 18 |
| battery input | meaning | 1 | 0 | 17 | 0 | 0 | 0 | 18 |

**LXP against EG4_HYBRID**

| Space | Axis | supported | documented | family-inferred | open | differs | absent | Shared |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| inverter holding | location | 9 | 199 | 51 | 0 | 0 | 0 | 259 |
| inverter holding | encoding | 7 | 196 | 44 | 11 | 1 | 0 | 259 |
| inverter holding | meaning | 1 | 192 | 65 | 1 | 0 | 0 | 259 |
| inverter input | location | 0 | 94 | 95 | 0 | 0 | 0 | 189 |
| inverter input | encoding | 0 | 91 | 95 | 3 | 0 | 0 | 189 |
| inverter input | meaning | 0 | 77 | 112 | 0 | 0 | 0 | 189 |
| battery input | location | 0 | 0 | 18 | 0 | 0 | 0 | 18 |
| battery input | encoding | 0 | 0 | 18 | 0 | 0 | 0 | 18 |
| battery input | meaning | 0 | 0 | 18 | 0 | 0 | 0 | 18 |

42 off-grid holding addresses rest on the SNA PRO-EU alone: 26, 55-58, 67, 75, 77, 83, 85, 90, 102, 105, 113, 115, 119-120, 125, 134-135, 146, 148-150, 152-153, 162, 164, 168, 176, 194-198, 201-202, 215-217, 253-254.

Entries graded below the hybrid one although nothing contradicts them:

| Family | What backs the location | Count | Addresses |
|---|---|---:|---|
| EG4_OFFGRID | supported | 106 | H 15, 19, 23-36, 38, 40, 42-45, 55-58, 60, 63-65, 68-73, 75, 77, 83, 85, 90-91, 99-102, 105, 107, 109, 113, 119, 125, 135, 144, 146, 148-150, 152-153, 158-160, 162, 164, 168-169, 194-198, 201-202, 204, 213-217, 220-223, 227-229, 253-254; I 4, 11-12, 20, 24, 58, 69, 81-82, 98, 121-122, 129-130, 153, 170; B 5008 |
| EG4_OFFGRID | documented | 110 | H 7-8, 12-14, 16, 37, 39, 41, 46-53, 59, 61-62, 76, 78-81, 84, 86-89, 96-97, 106, 108, 112, 124, 137, 145, 151, 154-157, 163, 165-167, 181-191, 203, 205-208, 218-219, 224, 226; I 0-3, 7-10, 15-17, 19, 23, 26-29, 33-34, 36-40, 42, 50, 52, 56, 60, 62, 64-67, 83, 95-97, 101-104, 106 |
| EG4_OFFGRID | family-inferred | 38 | H 1-2, 54, 122, 178, 237, 244-252, 256-260, 500, 556, 612, 668; I 210, 232; B 5003-5005, 5009-5017 |
| LXP | supported | 7 | H 74, 103, 115, 134, 176-177, 233 |
| LXP | documented | 226 | H 7-8, 12-16, 19, 21-65, 67-73, 75-81, 83-91, 96-97, 99-102, 105-110, 112-113, 116, 118-120, 124-125, 135, 137, 144-146, 148-169, 181-191, 194-198, 201-208, 213-224, 227-228, 230, 232, 237; I 0-4, 7-12, 15-17, 19-20, 23-24, 26-30, 33-34, 36-40, 42, 44, 50, 52, 56, 58, 60, 62, 64-67, 69, 83, 95-97, 101-104, 106, 114, 121-123, 129-130, 153, 170-172 |
| LXP | family-inferred | 53 | H 0-2, 121-122, 178, 226, 229, 238-240, 244-254, 256-260, 268-274, 500, 556, 612, 668; I 210, 232; B 5003-5005, 5008-5017 |

<!-- /families -->

## Rebuilding

`uv run python scripts/compare_register_families.py` rebuilds the YAML and the tables above from `register-map.yaml`; `--check` reports whether they are current. (If rebuilding `register-map.yaml` first on a fresh clone, see `REGISTERS.md` for fetching the source PR refs.) Judgements that need a person are in `JUDGED` in that script.
