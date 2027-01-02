# Register map

[register-map.yaml](register-map.yaml) is one map of the EG4 and Luxpower registers, merged from four research PRs:
two independent maps ([#449](https://github.com/joyfulhouse/pylxpweb/pull/449) by Codex, [#450](https://github.com/joyfulhouse/pylxpweb/pull/450) by Opus) and two sets of live, read-only observations ([#452](https://github.com/joyfulhouse/pylxpweb/pull/452) by Codex, [#454](https://github.com/joyfulhouse/pylxpweb/pull/454) by Opus).
#454 also has a static analysis of four firmware images: FAAB-27 (hybrids), CEAA-05 (12000XP), CCAA-xx15 (6000XP) and IAAB-16 (GridBOSS).

Use this dataset as the graded research archive. Research grades describe evidence strength independently of runtime access policy (see [FAMILIES.md](FAMILIES.md) and the v4 architecture specification in `eg4_web_monitor/docs/v4/`). Do not blindly generate unsafe or unvalidated writes from ungraded entries — every runtime write still enforces limits, device-kind checks, and danger-list guards.

- **H20 is unresolved, and writes to it stay refused.** See [below](#h20).
- **Live evidence comes from one site:** an 18KPV, a FlexBOSS21 and a GridBOSS, one firmware version each. For other models there are only owner reports: five registers and one bit on 12000XP and 6000XP units, and the low byte of H20 on an LXP-LB-BR.
- **Models are compared in [FAMILIES.md](FAMILIES.md).** Inverter families share addresses, but not always units or behaviour.
- **There is no portal dump from a confirmed LXP-US unit.** `docs/inverters/LXPUS810K_43XXXXXX94` carries the portal's label "LXP-US 8-10K", but its masked serial and firmware match an inverter whose owner calls it an LXP-LB-BR 10kW ([#121](https://github.com/joyfulhouse/pylxpweb/issues/121)). [#126](https://github.com/joyfulhouse/pylxpweb/issues/126) reports the same model word for that model. No grade rests on the dump being a US unit.
- **Few registers are confirmed live.** Of 2,780 register and family pairs, 94 are, and 6 more are owner-reported, one of them for a single bit; 1,159 are only inferred.

## Coverage

Registers per space and family, each counted once at its best grade. Battery words count once, not once per slot.

<!-- coverage -->

| Space | Family | Live-confirmed | Owner-reported | Cloud-correlated | Vendor-documented | Inferred | Total |
|---|---|---:|---:|---:|---:|---:|---:|
| inverter holding | EG4_HYBRID | 32 | 0 | 220 | 253 | 14 | 519 |
| inverter holding | EG4_OFFGRID | 0 | 3 | 0 | 203 | 266 | 472 |
| inverter holding | LXP | 0 | 0 | 0 | 229 | 254 | 483 |
| inverter input | EG4_HYBRID | 30 | 0 | 48 | 32 | 104 | 214 |
| inverter input | EG4_OFFGRID | 0 | 3 | 0 | 169 | 42 | 214 |
| inverter input | LXP | 0 | 0 | 0 | 213 | 1 | 214 |
| gridboss holding | GRIDBOSS | 11 | 0 | 102 | 0 | 240 | 353 |
| gridboss input | GRIDBOSS | 12 | 0 | 48 | 0 | 176 | 236 |
| battery input | EG4_HYBRID | 9 | 0 | 4 | 0 | 12 | 25 |
| battery input | EG4_OFFGRID | 0 | 0 | 0 | 0 | 25 | 25 |
| battery input | LXP | 0 | 0 | 0 | 0 | 25 | 25 |
| **All** | | **94** | **6** | **422** | **1099** | **1159** | **2780** |

<!-- /coverage -->

For hybrid holding registers, 221 of the vendor-documented words are the weekly schedules (H500-H723), known from one firmware image and read only as 0.

The `unmapped` key in the YAML lists the address ranges with no graded claim.
GridBOSS inputs 50, 51 and 84-87 are among them: one source asserts that they hold generator energy, and nothing supports it.

## Grades

Strongest first. A grade covers the address, name and encoding, not what a setting does.

| Grade | Meaning |
|---|---|
| live-confirmed | A nonzero decode was seen live and checked a second way on the same family, or a recorded setting change moved it. |
| owner-reported | The owner of a named unit published reads that match a second source, or a setting change that moved the word. We did not read it ourselves, and it covers that model and firmware only. |
| cloud-correlated | A cloud field is tied to the register, but one value, a zero or a look-alike leaves part of the decode open. |
| vendor-documented | The protocol table for that family lists it, or a published firmware trace shows it. `basis` says which. |
| inferred | Library definition, another family's table, a bare portal label or reasoning. |

How the sources were merged:

- **Grades are never raised by agreement alone.** #449 and #450 often read the same documents, so two matching claims count once.
- **Some #454 grades are lowered**, and each entry says why:
  - The minute byte of a time was 0 in every reading.
  - There was one value and no local entity to check it.
  - Only another family's table lists the register.
  - The GridBOSS only had the inverter's label for the address or field.
  - A packed field had one constant value and no local reading of its own. Being the only bit that fits is one observation.
- **A packed word takes the grade of its weakest field.** Each field also has its own grade. The exception is an entry for a named model that covers single bits; `grade_covers` then says which (H110 on the 12000XP).
- **A family gets its own entry when its evidence differs.** A hybrid reading is never copied to off-grid or LXP. If it contradicts their vendor table, the entry says so. [FAMILIES.md](FAMILIES.md) labels what is assumed from the hybrids; that label is not a grade.

- **Firmware findings raise no live grade.** They cover one image per family (FAAB-27, CEAA-05, CCAA-xx15 and IAAB-16), and appear as a note that starts with "Firmware". The only grades they changed are the weekly schedules on hybrids, from inferred to vendor-documented.
- **#450 repeats #454's readings and an lxp-bridge register list.** The readings are counted once. The list agrees with the LXP entries and changed no grade.

`conflicts` holds every disagreement and `sources` names the PR and the row or key inside it.

## H20

The PV input mode. The 18KPV reads 0 (no PV) and the FlexBOSS21 reads 4 (PV1 and PV2), both with a zero high byte. In a [write test through the portal](https://github.com/joyfulhouse/pylxpweb/blob/f634bdfde672148efedb9ddfd77592e66db04430/docs/registers/live/LIVE-WRITES.md) the 18KPV stored and read back every value from 1 to 7, also with a zero high byte. It has no PV connected, so what a mode does was not seen.
On one LXP-LB-BR unit with firmware EAAB-2A2B, the owner set all eight modes in the portal and read 0x0200 to 0x0207 locally ([eg4_web_monitor #798](https://github.com/joyfulhouse/eg4_web_monitor/issues/798), 2026-12-22). So the low byte is the mode there and the high byte stays 0x02. A second unit at the site was only seen at 0x0200. This is owner-reported, not one of our own readings. On the older EAAB-2728 the same two units read 0 in the whole word ([#603](https://github.com/joyfulhouse/eg4_web_monitor/issues/603)), so the high byte is not fixed for the model.

| Where | What is known |
|---|---|
| FAAB-27 firmware (one image) | The mode is the whole word, 0-7. A write of 8 or more is refused, and the high byte always reads 0. |
| Other hybrid firmware | Not checked. |
| LXP-LB-BR, EAAB-2A2B, one site | The low byte is the mode, 0-7. **Open:** what 0x02 in the high byte means. The same units read 0 on EAAB-2728 with the same parallel settings (H112, H113), so the wiring alone is probably not the cause. The update may be. |
| LXP-LB-BR, other firmware or wiring | **Open.** Two units wired two-phase show code 4 as PV1 and PV2, the hybrid label, but that is the portal's decoded value and does not show the high byte. The same goes for an older dump (EAAB-2626) that shows 0. |
| 12000XP (CEAA-05) and 6000XP (CCAA-xx15), one image each | The mode is one byte, 0-4, and the high byte always reads 0. 5 and above are refused. 1 and 2 are accepted, but a settings check turns them into 4. **The values mean something else than on hybrids**; see below. One 12000XP reads raw 4. No mode change is on record. |

What a value means depends on the model. Three published variants and the 12000XP's own menu disagree:

| Variant | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| Two inputs | none | PV1 | PV2 | parallel | separate | | | |
| 12KHybrid | none | PV1 | PV2 | PV3 | PV1+2 | PV1+3 | PV2+3 | all |
| TriP 6-20k | independent strings | parallel 1+2 | parallel 1+3 | parallel 2+3 | parallel all | | | |
| 12000XP menu | DC source input | unused | unused | Same for 2 MPPTs | PV1,PV2,independent | refused | refused | refused |

The 6000XP image has no menu text, but its limits and settings check are the same, so the 12000XP names probably apply. The portal of a BR unit lists the 12KHybrid names. Nothing ties a variant to EU or US firmware, so do not choose one automatically. They are in the YAML under `enumerations`.

Every H20 entry keeps `status: unresolved` and `access: refused`. On a BR unit, a write of 0 over the dongle was acknowledged and the word stayed 512, so it is not known what a local write must contain. The FAAB-27 result must not be carried over to BR models.
On a GridBOSS, H20 is a different register: two bits per smart port (confirmed in the IAAB-16 image). Never write a PV input mode there.

## Where the sources disagree

Only the cases that change a decode are listed. "Hybrid" means the 18KPV and FlexBOSS21.

| Register | Claims | Kept |
|---|---|---|
| H26 | Library: ten LSP schedule bits. Vendor and portal: grid connect high voltage. | Voltage, 0.1 V. |
| H59-H62 | Library: two reactive modes (0-4) and two signed percents. Vendor and portal: reactive command type, active percent, reactive percent, power factor. | Vendor and portal. Hybrids read 0, 100, 100 and 1000. |
| H66, H74, H82, H103 | Vendor: percent. Live: 0.1 kW steps. | 0.1 kW on hybrids. H66 read 0 there, so it stays cloud-correlated. |
| H68-H73 | Library: hour, minute, hour, minute, two enable flags. All other sources: three packed start and end times. | Packed: hour in the low byte, minute in the high byte. Nonzero minutes were read in H68 on a 12000XP and in H68 and H152 on an SNA PRO-EU. The FAAB-27, CEAA-05 and CCAA-xx15 images confirm the layout. |
| H90, H91 | Library: small index values. Hybrids read 240 and 60. | Volts and hertz. |
| H101, H102 | Vendor and library maximum: 140 A. Hybrids read 250. | Amps; the 140 A limit is wrong for these models. |
| H115, H134 | Vendor: 0.01 Hz. Hybrids read 60040 for 60.04 Hz. | 0.001 Hz on hybrids. 0.01 Hz on an SNA PRO-EU. The CEAA-05 (12000XP) and CCAA-xx15 (6000XP) images have no write handler for them. |
| H176, H177 | Vendor and library: W. Portal: 120 is 12 kW. | 0.1 kW on hybrids. H176 read only 65535, which may mean no limit. Off-grid H177 is in watts; H176 differs between models. |
| H179 bit 3 | Library and vendor: battery wakeup. Portal and recorded toggles: PV sell to grid. | PV sell to grid on hybrids. |
| I19 | #450: a flat 0.001. #449, vendor and the library's own description: two branches, x/1000 up to 1000 and (1000-x)/1000 above it. | Two branches. Only 1.0 was seen live. |
| I21, I22 | Vendor and library: S and T phase voltage. Firmware traces and live values: something else. | Unresolved on hybrids and on the 12000XP image. The table's names stay for the 6000XP. |
| I72-I75 | Library: PV and battery current. Vendor: grid auto-test. | Vendor. No live read tells them apart. |
| I81, I82, I98 | Vendor: 0.01 A. Live: 0.1 A. | 0.1 A on hybrids, and it fits a 12000XP. The cloud field for I98 uses 0.01 A. |
| I123 | Library and vendor: generator power. Firmware trace of the 12000XP: a seconds counter. | Counter on that image, generator power elsewhere. The same applies to I124-I126: status words there, generator energy elsewhere. |
| I131, I132 | Library and vendor: L1 and L2 apparent power. Firmware trace of the FlexBOSS: a directional quantity and an event counter. | The trace, unresolved, on hybrids. Apparent power elsewhere. |
| H601, H603, H606 | Portal: three separate settings. FAAB-27 firmware: words of the weekly forced-charge schedule. | Both, unresolved. The portal's names may hold on another family. |

## Unresolved

- H20: what each mode does on the 12000XP and 6000XP, and the high byte on firmware other than FAAB-27, CEAA-05 and CCAA-xx15. For BR models: what 0x02 means, other firmware versions and other wiring.
- Off-grid H11, H22, H66, H74, H82, H103, H120 and H176: the unit or meaning. See [FAMILIES.md](FAMILIES.md#off-grid-conflicts).
- H601, H603 and H606: see the table above. All read 0.
- H500-H723, the weekly schedules: the layout comes from one firmware image. Only the four block starts are tied to a portal name, and all words read 0.
- H179 bits 9 and 10 (battery charge and discharge control): the FAAB-27 firmware always stores them equal, so the two controls cannot differ. Not tested on a device.
- H0-H1: only the power rating was placed. H19: bit 15, and the field widths outside the FAAB-27 image.
- H21, H110, H120, H179, H226, H233: most bit positions follow a table or the portal's order.
- I13, I14, I21, I22, I131, I132 on hybrids, and I14, I21, I22, I124-I126 on the 12000XP: meaning unknown.
- GridBOSS H227: time unit. H318 and H321: nonzero and unnamed. H2032-H2098: a copy of H253-H319.
- GridBOSS H225 can start a generator. Treat it as diagnostic only.

## Corrections needed in the library

The table describes version 0.10.0b24. Fixes: H68-H73 in [#458](https://github.com/joyfulhouse/pylxpweb/pull/458) and [#462](https://github.com/joyfulhouse/pylxpweb/pull/462), the `INPUT_*` constants and the H103 comment in [#459](https://github.com/joyfulhouse/pylxpweb/pull/459), GridBOSS port 1 in [#460](https://github.com/joyfulhouse/pylxpweb/pull/460), and I81/I82 from the cloud in [#461](https://github.com/joyfulhouse/pylxpweb/pull/461). [#463](https://github.com/joyfulhouse/pylxpweb/issues/463) tracks the rows that need more evidence or would break callers.

| Register | Library in 0.10.0b24 | Needed | Evidence on hybrids | Changes what users see? |
|---|---|---|---|---|
| H68-H73 | Flat hour, minute and enable definitions | Packed times | H68 and H69 hour byte checked twice; H72 = 21 on one unit | Definitions: no. Removing the two schedule flags from `get_ac_charge_settings()`, which look for the old enable keys: yes |
| H103 | A comment says whole percent | 100 W steps, as the definition already says | live-confirmed | No |
| H66, H74, H82, H103, H202 | Scale 1 with a W or V unit; callers divide | Nothing for now. Local readers rely on the raw value. | live-confirmed (H74, H82, H103) | Yes, if the scale field changed |
| H101, H102 | Maximum 140 A | At least 250 A | live-confirmed | Only for callers that enforce the bound |
| I81, I82 from the cloud | `maxChgCurr` divided by 100: 6000 is 60 A | Divided by 10: 600 A, as the local path has it | live-confirmed (I81). Captures from an LXP-EU 12K and a 12000XP agree. | Python callers in cloud mode only, by a factor of 10. No Home Assistant entity or write uses it |
| I4, I6-I59, I81, I82, I98 | Older `INPUT_*` constants have wrong addresses or scale comments | The addresses in the typed table | live-confirmed for part of the block | No known user |
| GridBOSS I18-I25 | No cloud field | `smartLoad1L1RmsCurr` to `smartLoad4L2RmsCurr` | live-confirmed for port 1 | No; the cloud path already reads them |
| H59-H62 | Wrong names, bounds and signs | Vendor names and ranges | cloud-correlated | Yes, if the names change |
| H26 | LSP bits | Voltage, 0.1 V | cloud-correlated | Yes |
| H176, H177 | W; keys the portal does not return | On hybrids 0.1 kW; off-grid H177 is in watts, so not for every family. `HOLD_MAX_AC_INPUT_POWER` and `HOLD_MAX_GENERATOR_INPUT_POWER` | cloud-correlated | Yes |
| H90, H91 | Index values | Volts and hertz | cloud-correlated | Yes |
| I19 | Flat 0.001 on the local path | The two branches above, so 1500 is -0.5 and not 1.5 | vendor-documented; only 1.0 was seen | Yes, for a leading power factor |
| H115, H134 | Not defined | 0.001 Hz on hybrids, 0.01 Hz on an SNA PRO-EU | cloud-correlated; the firmware limits fit | New entries only |
| H179 bit 3 | Definition key `FUNC_BAT_WAKEUP_EN`; the parameter table already has `FUNC_PV_SELL_TO_GRID_EN` | `FUNC_PV_SELL_TO_GRID_EN` | live-confirmed (recorded toggles) | Yes, if the key changes |
| H500-H723 | The first word of each slot is power | Power in the low byte, SOC in the high byte | one firmware image | No; the definitions are not used yet |

## Rebuilding

On a fresh clone, first fetch the four research PR refs:

```bash
git fetch origin refs/pull/449/head refs/pull/450/head refs/pull/452/head refs/pull/454/head
```

Then run `uv run python scripts/consolidate_register_map.py` to rebuild the YAML and coverage table from the pinned commits (`--check` reports whether they are current). Hand decisions are in `OVERRIDES` in that script.
