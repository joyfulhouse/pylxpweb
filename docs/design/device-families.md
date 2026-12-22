# Device families: are HYBRID and OFF_GRID enough?

Status: proposal, analysis only. No code changes here.
Checked against pylxpweb `be02b99`, eg4_web_monitor `bd9b6f2`, the family comparison in #468 (`8321bb9`, still in review) and the firmware notes in #454 (`f634bdf`).

## Answer

- **Keep the families** `EG4_OFFGRID`, `EG4_HYBRID`, `LXP` and `UNKNOWN`, with their stored names and aliases.
- **The inverters do share their register addresses.** They do not share all units, meanings, accepted values and labels.
- **Off-grid against the rest is a real difference.** `EG4_HYBRID` against `LXP` is not a register difference: the same firmware runs on both sides of that line.
- **GridBOSS is separate in practice, but nothing in the library enforces it.** Add a device kind (inverter or GridBOSS) above the family.
- **Add one small thing below the family:** the firmware line (`FAAB-27`, `CEAA`, ...), as a derived value. Use it only where a real case needs it.

## Evidence grades

| Grade | Meaning |
|---|---|
| firmware | Traced in a decoded image. Covers that image only. |
| live | Raw register read from a unit, by us or by its owner. |
| portal | Decoded value from a portal dump. The portal uses one list of names for all inverters, so a name proves little. |
| vendor | Protocol tables only. The EG4 and Lux Power tables share a template and can be wrong together. |
| code | Read in the source, or seen by running it. |
| inferred | Our conclusion from the above. |

## The ten type codes

Register 19 holds the type code. Firmware codes that differ only in letter case (`fAAB`, `FAAB`) are treated as one line here. What the case means is unknown.

| Code | Model | Family today | Firmware seen | Source | Unknown |
|---:|---|---|---|---|---|
| 54 | 12000XP | EG4_OFFGRID | CEAA-000507, CEAA-0709 | portal dump, eg4 #766 (live), images CEAA-05 and ceaa-0709 | DSP side. Whether any 6000XP reports 54, as some comments say. |
| 2102 | 12000XP | EG4_OFFGRID | none recorded | eg4 #659 (live) | Firmware. CEAA is assumed. |
| 38 | 6000XP | EG4_OFFGRID | CCAA-1515, CCAA-1E1515 | eg4 #739, #745 (live), image CCAA-xx15 | H20 names, most inputs |
| 16390 | SNA PRO-EU 6.5K | UNKNOWN, on purpose | CHAA-0606 | eg4 #760: raw H0-H255 and portal values of one unit | No image. Accepted write ranges. |
| 2092 | 18KPV | EG4_HYBRID | FAAB-2525, FAAB-2727 | portal dump, #454 (live), image FAAB-27 | - |
| 2092 | 12KPV | EG4_HYBRID | EAAB-2525 | one portal dump | No raw read. No EAAB image. |
| 10284 | FlexBOSS18, FlexBOSS21 | EG4_HYBRID | FAAB-2525, FAAB-2727 (21 only) | portal dumps, #454 (live), image FAAB-27 | - |
| 12 | LXP-EU 12K | LXP | FAAB-2525 | two portal dumps, eg4 #129 | Raw reads. Scales rest on vendor tables. |
| 20 | GEN-LB-EU 3.6K | LXP | ACAB-0C0A | eg4 #612 | Nearly everything. The family was assigned by name. |
| 44 | LXP-LB 8-10K, LXP-LB-BR | LXP | EAAB-2626, EAAB-2A2B | portal dump, eg4 #798 (live, H20 only) | No EAAB image. No confirmed US unit. |
| 44 | 18kPV units | LXP | FAAB-2525, FAAB-2727 | eg4 #159, #728 | Raw reads, model words |
| 50 | GridBOSS | none (own class) | IAAB-1300, IAAB-1600 | four portal dumps, #454 (live), image IAAB-16 | Most write effects |

Outside the ten: an LXP 3.6K on AAAA-221D reads **0** in register 19 (eg4 #767), so its family is UNKNOWN.

**Vendor tables only:** nearly every statement about `LXP` units with codes 12, 20 and 44. The exceptions are H20 on LXP-LB-BR, one H103 reading, and owner charts for I127-I128 and I131-I132.

### What the code is made of

| Code | Hex | Machine | ODM | Base |
|---:|---|---:|---:|---|
| 2092 | 0x082C | 0 | 4 | 0x2C |
| 10284 | 0x282C | 1 | 4 | 0x2C |
| 44 | 0x002C | 0 | 0 | 0x2C |
| 12 | 0x000C | 0 | 0 | 0x0C |

- FAAB-27 builds register 19 as `machine << 13 | ODM << 9 | base`, with base 0x2C or 0x0C depending on bit 3 of H1 (firmware).
- That bit agrees with the portal's `usVersion` in all 13 dumps (portal). `docs/DEVICE_TYPES.md` says bit 0, which the LXP-EU dumps contradict.
- So an 18KPV and an LXP-LB differ in the ODM field, and an LXP-LB and an LXP-EU in the market bit. None of these fields describes registers.
- ODM is not a reliable brand mark either: a 12000XP reports 54 (ODM 0) or 2102 (ODM 4), and some 18kPVs report 44.
- **Do not decode other codes this way.** The layout is confirmed for one image. Low bytes also collide: 2092 and 44.

## 1. One shared inverter table with exceptions

**Yes, for addresses.** No setting is known to sit at another address on another inverter family. The strongest support is firmware (CEAA, CCAA, FAAB) and the raw dump of the SNA PRO-EU. For LXP it is almost only vendor tables, so "no exception known" is weaker there.

**No, for the rest.** Counterexamples to "the inverters should be the same":

| Register | Hybrid (FAAB-27) | Elsewhere | Follows | Grade |
|---|---|---|---|---|
| I21, I22 | DSP word | Another composite word on CEAA | firmware line | firmware |
| I123 | Generator power | Seconds counter on CEAA | firmware line | firmware, live |
| I124, I125 (32-bit, uses I126) | Generator energy | Status words on CEAA | firmware line | firmware |
| I131, I132 | Directional power, event counter | Apparent power per leg on CEAA. On EAAB an owner's chart fits apparent power. | firmware line | firmware; EAAB: owner report |
| I25 | Calculated | Measured on CEAA | firmware line | firmware |
| 51 inputs, including I171-I173 (load energy) | Present | Missing on the 12000XP | firmware line | firmware |
| H0 bits 5-7 | Rating code 6 = 18 kW | 6 = 12 kW (54), 6 kW (38) | type code | portal, live |
| H20 values | 0-7 | 0-4 on CEAA and CCAA, 1 and 2 become 4 | firmware line | firmware |
| H20 high byte | Always 0 | 0x02 on one LXP-LB-BR site | unknown, see section 2 | live |
| H21 bit 7 | AC charging on | Stored, unused on CEAA and CCAA | firmware line | firmware |
| H66 | 0.1 kW | Percent fits; more than 100 is refused | off-grid lines | portal, live, firmware (limit) |
| H67, H161 | H67 stops AC charging | H161 does | off-grid lines | firmware |
| H115, H134 | 0.001 Hz | 0.01 Hz on CHAA. No write handler on CEAA and CCAA. | firmware line | live, firmware |
| H158 | 400-570 | 384-570 on CEAA and CCAA | firmware line | firmware |
| H177 | 0.1 kW | 1 W | off-grid lines | portal, live |
| H233 | Bit 0 starts quick charge | Rejected on CEAA; only bits 1-2 used on CCAA | firmware line | firmware |
| H234 | Duration | Starts the charge on CCAA | firmware line | live |
| H16, H22, H67, H115-H118, H134-H136 | Writable | No write handler on CEAA and CCAA | firmware line | firmware |

Open, so not usable either way: H11, H22, H74, H82, H103, H110, H116-H118, H120, H135, H136, H176, H179, H193, H230-H232, I13, I14, I193, I194. For LXP, the scales of H66, H74, H82, H115, H134, H136, H176, H177, H193, I81, I82 and I98 are open too.

**What the library has today:** one table, with exceptions for I123-I125 (not off-grid) and I190-I191 (LXP only), and none for holding registers. Off-grid scales and limits are handled in eg4_web_monitor or not at all.

## 2. Which level does each difference follow?

| Difference | Right level | Why |
|---|---|---|
| Register set | Device kind | GridBOSS reuses 74 input and 51 holding addresses for other things |
| Meaning, unit, existence, accepted values | Firmware line, sometimes the version | See the table above |
| Labels of modes | Firmware line | H20 has other names in the CEAA menu |
| Power limits | Type code and rating code | The rating code only makes sense with the type code |
| Sell-back to the grid | Family | Off-grid units cannot do it. This is what the family is good at. |
| Supported controls | Firmware line for register writes; a detected capability where the portal reports one | AC couple and smart load are already probed |
| Phases | The installation, chosen by the user | Type 44 runs split-phase and, in a parallel pair, three-phase (#798). The type code gives only a default. |
| PV string count | Model (type code and rating) | A 12000XP has two MPPTs by its own menu, and I3 is a constant 0. The library falls back to 3. |
| Firmware quirks (H179 bits 9 and 10 linked, H226) | Firmware version, and for H226 also ODM | firmware |

### The awkward cases

| Case | Result |
|---|---|
| 6000XP and 12000XP | Same family is right for sell-back, H20, H67/H161. Wrong for H233/H234 quick charge, which needs the firmware line. |
| SNA PRO-EU (16390) | Looks like off-grid (SNA portal page, H161, H66), but has one phase, other units and no traced write limits. Mapping it to `EG4_OFFGRID` would open controls nobody has tested. Keep UNKNOWN. |
| 18kPV with code 44 | The family is wrong for its registers. See the proposal below. |
| LXP-LB-US and LXP-LB-BR | Cannot be told apart: same code, and the portal calls a BR unit "LXP-LB-US 10K". |
| H20 = 0x02nn on LXP-LB-BR | May not be a model difference. Two other units with the same EAAB-2A2B show plain modes in the portal. They are wired for two phases, the affected site for three. The portal hides the high byte, so this is open. |
| LXP-EU 12K | Runs FAAB-2525, like the hybrids. Only its family says LXP. |
| GEN-LB-EU | A firmware line of its own. `LXP` is a guess that opens controls. |
| FlexBOSS and 18KPV | Same image file, same family. Only power and name differ. This case supports the current split. |
| 12KPV | The opposite counterexample: family hybrid, firmware EAAB. Rules proven on FAAB-27 are applied to it without evidence. |
| Unknown codes, and 0 | Sensors work with the hybrid table, controls stay closed. That is the right default. |

## 3. GridBOSS

**No shipped path was found that applies inverter tables, limits or families to a GridBOSS, or the reverse** (code). It has its own class, input table, cloud endpoint and entities. Two old mix-ups at shared input addresses were fixed one by one: the serial number at I115-I119 (#593) and the parallel settings at I113 (#596).

The library itself does not prevent new ones. Seen with a fake transport:

| Call | Result |
|---|---|
| `read_named_parameters(20, 1)` on a GridBOSS | `{"HOLD_PV_INPUT_MODE": 85}` |
| `write_named_parameters({"HOLD_PV_INPUT_MODE": 4})` on a GridBOSS | Accepted. Overwrites all four smart port modes. |
| `write_named_parameters({"BIT_MIDBOX_SP_MODE_1": 2})` on an inverter | Accepted. Changes PV input mode from 4 to 6. |
| `read_runtime()` on a transport without a family | Decoded as `EG4_HYBRID`, also for a GridBOSS (read in the code) |

A guard was planned (`_device_type = "MIDBOX"` in `transports/protocol.py`), but nothing sets it.

**So yes, add a device kind.** It should not be a member of `InverterFamily`: that would reach every place that loops over inverter families, such as the register tables and eg4's contract tests.

### Device-kind guard (pylxpweb, separate PR)

- `DeviceKind`: `INVERTER`, `GRIDBOSS`, `UNKNOWN`.
- One function from the type code: 50 is a GridBOSS, 0 or unread is UNKNOWN, anything else is an inverter. Cloud devices use the API's `deviceType` (9 or 6).
- The other tests for 50 (`is_midbox_device`, `is_gridboss_device`, `DEVICE_TYPE_MIDBOX`) call it.
- `MIDDevice` and the inverter classes set the kind on their transport when they are created or attached. eg4's bus wrapper has to pass it on.
- **Refuse a named write only when the kind is known and does not match the name.** An UNKNOWN kind behaves as today. That matters because eg4 writes smart port modes through a transport that has no kind today, and an LXP 3.6K reads 0.
- **Names shared by both devices stay allowed**, such as the serial number and clock.
- Named reads on a known GridBOSS return the smart port names for H20. This changes the output for library users, so it belongs in the changelog. eg4 does not make this call.

## 4. Where the mappings disagree today

| # | Disagreement | Effect on users |
|---:|---|---|
| 1 | Two type-code tables in pylxpweb (`DEVICE_TYPE_CODE_TO_FAMILY`, `get_model_family_name`). All ten codes agree, except 50: UNKNOWN in one, "GridBOSS" in the other. | None today. A new code has to be added twice; eg4 #739 was this kind of bug. |
| 2 | GridBOSS is called "GridBOSS", "MID_DEVICE", "MIDBOX" and "gridboss". `resolve_family("MID_DEVICE")` raises. | None in eg4, which filters it first. Other users of `TransportConfig.from_dict` get an error. |
| 3 | Unknown codes: eg4 stores `EG4_HYBRID`, pylxpweb says `UNKNOWN`. | First refresh assumes hybrid features, later ones do not. Controls stay closed. |
| 4 | No family means "decode as hybrid" in a transport, `UNKNOWN` means "decode nothing". | None today. The SNA PRO-EU code works around it. |
| 5 | Phase default for code 20: eg4 split-phase; pylxpweb single-phase, but with the three-phase flag set. | Local setup suggests L1/L2 sensors for a European unit. Cloud entries get R/S/T sensors. The user can correct only the local one. |
| 6 | Phase default for code 12: eg4 three-phase; pylxpweb single-phase, with the three-phase flag set. | R/S/T sensors by default. Two owners report that S and T are not usable on a single unit. |
| 7 | `migrate_legacy_entry` writes `family`; every reader uses `inverter_family`. | See below. |
| 8 | `INVERTER_FAMILY_DEFAULT_MODELS` lacks `LXP_LV`. | Such an entry without a model starts as "18kPV". |
| 9 | `MODEL_NAME_FAMILY_FALLBACK` lacks the library's own names ("EG4-12KXP", "EG4-6KXP"). | The fallback misses those names when the type code is unknown. It affects sensors only, never controls. |
| 10 | `SUPPORTED_INVERTER_MODELS` | None: no code uses it. |

`LEGACY_FAMILY_MAP` and the library's deprecated names are identical.

### Migration-key fix (eg4, separate PR)

Affects only entries that were created as version 1 and migrated. They have no `device_type_code` and no usable family.

- **Today:** the first refresh knows nothing about the family and creates nearly every sensor. The live type code corrects the running features later.
- **Fix the writer and the stored entries.** Rename `family` to `inverter_family` when the latter is missing. Correcting only the writer leaves migrated entries broken.
- **Do not let the stored family delete anything.** In version 1 the user chose it by hand. `_async_cleanup_family_excluded_entities` acts on any resolved family, so a wrong stored value could remove real sensors before the first live read. The cleanup should wait while `family_source` is set. `_resolved_family_signature` must then include that source, or the cleanup will not run again once the live read confirms the same family.
- **Visible effect:** split-phase units with a stored EG4 family stop getting R/S/T sensors at setup. Existing registry entries stay, as unavailable. An `LXP` entry still gets everything, because LXP needs the type code to choose the phases.

## 5. Where should capability live?

| | A. Keep as is, patch exceptions | B. Keep families, add the firmware line as a layer |
|---|---|---|
| Code 44 18kPV | One more special case in eg4 | `FAAB-27` rule covers it |
| 12KPV on EAAB | Stays wrong, or another special case | Same rule: the FAAB-27 evidence no longer applies to it |
| H20, H233/H234 | Already patched, with separate prefix checks | Same checks, one parser |
| New work per firmware | Find every check | One place |
| Risk | Low now, grows | Low if only existing checks move first |

**Recommendation: B, in its smallest form.** Not a table of capabilities per firmware. Four of the real cases already use the firmware prefix in eg4 (PV input mode, quick charge twice, the H68 write), each with its own parsing.

**The smallest version:**

1. `firmware_line(code)` in pylxpweb: `"fAAB-2727"` gives line `FAAB`, version `27`. Anything unreadable gives `None`. Derived when needed, never stored in a config entry.
2. Existing eg4 checks call it. No behaviour change.
3. A rule for a firmware line is added only with evidence from that line, and names it. Without a match, the family rule applies as today.
4. A firmware rule may **narrow** a write on its own. It may **open** one only after a live check.

### Rejected

- **Merge `LXP` into `EG4_HYBRID`.** It would remove working sensors from EAAB units, open hybrid-only schedule writes and unrestricted H20 writes on units nobody has tested, and include the ACAB and AAAA lines.
- **Split the families by firmware line.** Stored names, aliases and every family check would change, to fix a few cases.
- **Replace the family by the firmware line.** Entries created offline, and the first refresh, may not have it, and unknown lines would have no default.
- **Map codes by their low byte.** 2092 and 44 collide.

## Proposal for the user: the 18kPV that reports code 44

The question: treat it like a hybrid? Computed by running eg4's own rules for codes 44 and 2092 with everything else equal.

| If the family became `EG4_HYBRID` | Entities |
|---|---|
| Disappear | `eps_apparent_power_l1`, `eps_apparent_power_l2`. On FAAB-27 they show a directional power and a counter, not apparent power (eg4 #548). |
| Appear (15) | Times: Peak Shaving 2 windows, Generator charge 2, Off-Grid 3, each with start and end (14). Number: AC Charge Start Battery SOC. |
| Change | Start Discharge Power minimum from 0 to 50 W. The Inverter Family sensor shows `EG4_HYBRID`. In local mode, H160-H161, H206-H212, H218-H219, H232, H256-H259 and H269-H274 are read as well, so the existing peak shaving numbers get values. |
| Also change, unwanted | Local PV Input Mode writes would no longer check the firmware. |
| Stay | All other sensors, switches and controls |

**How reliably can it be recognised?**

- The *firmware image*: reliably, from code 44 and `FAAB-27`. The units labelled LXP-LB in our evidence run EAAB (a dump with 2626, a BR site with 2A2B), so they do not match.
- The *model*: not reliably. A real LXP-LB-US 12K could run FAAB too; the portal files the FAAB-27 image under `LXP_LB_8_12K`. The rating code may not separate them either, because an LXP-EU 12K has the same code 6 as an 18KPV.
- That is acceptable for removing the two sensors, because their registers follow the image. It is not enough for new writes: the FAAB image has at least one rule that depends on ODM (H226), and ODM is what differs here.
- The FAAB-2525 unit in #159 is not covered. The evidence is from FAAB-27.

**Existing history**

- Unique IDs and entity IDs of everything that stays do not change.
- The two removed sensors leave the entity registry, with a Repairs notice as in #548. Their recorded history is not deleted by this. Home Assistant may list their long-term statistics as having no entity.
- If a later release restores them, the same unique IDs are used. Name and area customisations may be lost.

**Suggested decision: do not change the family. Do this instead, in two steps:**

1. Stop creating the two sensors on FAAB-27, whatever the family. *Removes two wrong sensors from affected users.*
2. Add the 15 entities for code 44 with FAAB-27 only after the owner in #728 has sent a read-only capture of those registers next to the portal's values. *Adds controls, so it needs a yes and this evidence.*

## Other proposals that change behaviour

| Proposal | Effect | Evidence needed first |
|---|---|---|
| 12KPV on EAAB: bring back `eps_apparent_power_l1/l2` | Two sensors return | Raw I131-I132 under load from a 12KPV |
| Code 20: suggest single-phase, clear the three-phase flag | Default for new local entries; cloud entries lose R/S/T | Owner in #612 confirms the wiring |
| Code 12: suggest single-phase | Default for new local entries only | Owner reports exist (#159) |
| 12000XP: two PV strings | PV3 sensors go away | None for the 12000XP; 6000XP unknown |
| Off-grid H66: show percent, not kW | Unit and value of AC Charge Power change | A charge power reading at two settings |

## Steps

1. **Clean up, no behaviour change.** Build `get_model_family_name` from the one table, keeping its return strings. Remove `SUPPORTED_INVERTER_MODELS`.
2. **pylxpweb: device-kind guard**, as in section 3.
3. **eg4: migration-key fix**, as in section 4.
4. **pylxpweb: `firmware_line()`; eg4: use it in the existing checks.** Tests show the same decisions as before.
5. **Proposals**, one PR each, after the user's decision.

Steps 1 to 3 do not depend on each other. eg4 needs a pylxpweb release before it can use steps 2 and 4.

**Compatibility**

- Stored `inverter_family` values stay valid, including `MID_DEVICE` and the aliases `SNA`, `PV_SERIES`, `LXP_EU` and `LXP_LV`. Nothing new is stored.
- Keep the aliases as long as version 1 to 3 entries can hold them.

**Must not change without a separate decision**

- Entity unique IDs and device identifiers
- Which entities exist. Family also decides which entities are **deleted from the registry**.
- Scaling
- Write permissions. 16390, 0 and unknown codes stay closed.

## Limits

- One image per firmware line, no DSP code, no LXP-only image. No device was contacted for this analysis.
- "No shipped path" in section 3 comes from reading the callers in both repositories, not from a test on a GridBOSS.
- The entity comparison runs eg4's creation rules. It does not start Home Assistant.
