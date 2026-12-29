# Luxpower models: PV inputs and identification

Every inverter on [luxpowertek.com](https://luxpowertek.com/products), with its number of PV inputs and what we know about recognizing it. Checked on 2026-12-23 against the data sheets linked from each product page.

**To add a model we don't recognize yet**, open a [device sample](https://github.com/joyfulhouse/pylxpweb/issues/new?template=device_sample.yml).

## MPPTs, not strings

The inverter measures each **MPPT** (tracker), not each string. Two strings on one MPPT share one voltage and one power reading. So the MPPT count decides how many PV sensors a model gets: `2 (2:2)` means two MPPTs with two strings each, four strings in total, and needs PV1 and PV2 only.

`pv_string_count` in the code means this MPPT count.

## Models on the website

"Type code" is holding register 19. A dash means nobody has sent us one.

### Hybrid, single-phase

| Model | Sizes | MPPTs (strings) | Type code | Firmware |
|---|---|---|---|---|
| [GEN PRO-LB-EU](https://luxpowertek.com/hybrid-solar-inverter-gen-pro-lb-eu-8-12k/) | 8, 10, 12K (one sheet also lists 7K) | 3 (1:1:1) | - | - |
| [GEN3-LB-EU](https://luxpowertek.com/hybrid-solar-inverter-gen3-lb-eu-3-8k/) | 3, 3.6, 4, 4.6, 5, 6, 6.5, 7, 8K | 2 (1:1) | - | - |
| [GEN2-LB-EU 7-14K](https://luxpowertek.com/hybrid-solar-inverter-gen2-lb-eu-7-14k/) | 7, 8, 10, 12, 14K | 3 (1:1:1) | - | - |
| [GEN2-LB-EU 3-6K](https://luxpowertek.com/gen2-lb-eu-3-6k/) | 3, 3.6, 4, 4.6, 5, 6K | 2 (1:1) | 20, see note 1 | ACAB |
| [GEN-LB-EU 3-6K](https://luxpowertek.com/hybrid-single-phase-inverter-gen-lb-eu-3-6k/) | 3, 3.6, 4, 4.6, 5, 6K | 2 (1:1) | 20, see note 1 | ACAB |
| [GEN-LB-EU 7-10K](https://luxpowertek.com/hybrid-single-phase-inverter-gen-lb-eu-7-10k/) | 7, 8, 10K | 2 (2:2) | - | HAAA or EAAB (other projects) |
| [LXP-LB-EU 12K](https://luxpowertek.com/hybrid-inverter-single-phase-lxp-lb-eu-12k/) | 12K | 3 (2:1:1) | 12 (FAAB-2525), 2060 (FAAB-2A2B; note 6) | FAAB |
| [LXP 3-6K](https://luxpowertek.com/lxp-3-6k-hybrid-solar-inverter/) | 3, 3.6, 4, 4.6, 5, 6K | 2 | **0**, see note 2 | AAAA |

### Hybrid, split-phase

| Model | Sizes | MPPTs (strings) | Type code | Firmware |
|---|---|---|---|---|
| [GEN-LB-US PRO and 16K](https://luxpowertek.com/gen-lb-us-16k/) | 9.6K PRO, 12K PRO, 13K PRO, 16K | 3 (2:2:1) | - | - |
| [GEN-LB-US](https://luxpowertek.com/gen-lb-us-13k/) | 5, 8, 10, 13K | 2 (2:2) | - | - |
| [GEN-HB-US](https://luxpowertek.com/gen-hb-us-25k/) | 25K | **6** (2:2:1:1:1:1) | - | - |
| [LXP-LB-US 8-10K](https://luxpowertek.com/hybrid-split-phase-lxp-lb-us-8-10k/) | 8, 10K | 2 (2:2) | 44 expected, no confirmed US unit | EAAB expected |
| [LXP-LB-US 12K](https://luxpowertek.com/hybrid-split-phase-lxp-lb-us-12k/) | 12K, Pro 10K | 3 (2:1:1) | 44 expected, see note 3 | FAAB (other projects) |

### Hybrid, three-phase

| Model | Sizes | MPPTs (strings) | Type code | Firmware |
|---|---|---|---|---|
| [TriP2-LB-US](https://luxpowertek.com/hybrid-three-phase-inverter-trip2-lb-us-6-12k/) | 6, 8, 10, 12K | 3 (1:1:1) | - | - |
| [TriP2-HB-3P](https://luxpowertek.com/trip2-hb-3p-6-30k/) | 6, 8, 10K | 2 (1:1) | - | - |
| | 12, 15, 20, 25, 30K | 3 (2:2:2) | - | - |
| [TriP2-LB-3P](https://luxpowertek.com/trip2-lb-3p-5-20k/) | 5, 6, 8, 10, 12, 15, 20K | 3 (1:1:1) | - | - |
| [TriP](https://luxpowertek.com/hybrid-three-phase-trip-6-30k/) | 6, 8, 10K | 2, see note 4 | - | GAAA, GBaA (other projects) |
| | 12, 15, 20, 25, 30K | 3 (2:2:2) | - | GAAA, GBaA (other projects) |

### Off-grid (SNA, GETA)

| Model | Sizes | MPPTs (strings) | Type code | Firmware |
|---|---|---|---|---|
| [SNA](https://luxpowertek.com/off-grid-inverter-sna-3-6k/) | 3, 4, 5, 6K | 2 (1:1) | - | CBAA (other projects) |
| [SNA-EU 12-14K](https://luxpowertek.com/off-grid-inverter-sna-12-14k/) | 12, 14K | 2 (2:2) | - | CFAA (other projects) |
| [SNA2-EU-LT](https://luxpowertek.com/sna2-eu-lt-10-14k/) | 10, 12, 14K | 2 (2:2) | - | - |
| [SNA PRO-EU](https://luxpowertek.com/sna-pro-eu-3-6-5k/) | 3, 4, 5, 6, 6.5K | 2 (1:1) | 16390 (6.5K) | CHAA |
| [SNA US 6K](https://luxpowertek.com/off-grid-inverter-sna-us-6k/) | 6K | 2 (1:1) | 38 on the EG4 6000XP | CCAA |
| [SNA US 7.5-15K](https://luxpowertek.com/off-grid-inverter-sna-us-12k/) | 7.5, 8, 10, 12, 15K | 2 (2:2) | 54 (12K) | CEAA |
| [SNA-US 3K-120](https://luxpowertek.com/sna-us-3k-120/) | 3K | 2 (1:1) | - | - |
| [SNA PRO-US](https://luxpowertek.com/single-phase-eco-hybrid-inverter-sna-pro-us-4-5k/) | 4.5K-120 | 2 | - | - |
| [GETA-LB-EU](https://luxpowertek.com/off-grid-inverter-geta-lb-eu-1-6kw/) | 6K | 2 (1:1) | - | - |
| | 1.5, 2.5, 3.6K | not published | - | - |

### All-in-one and AC-coupled

| Model | Phase | MPPTs (strings) | Type code | Firmware |
|---|---|---|---|---|
| [Eco Beast](https://luxpowertek.com/all-in-one-ess-eco-beast/) | single | 2 (1:1) | - | - |
| [Eco Beast Pro](https://luxpowertek.com/all-in-one-system-eco-beast-pro/) | single | 2 (1:1) | - | - |
| [LiteStor](https://luxpowertek.com/hybrid-split-phase-all-in-one-ess-litestor/) | split | 3 (1:1:1), see note 5 | - | - |
| [LXP 3600 ACS](https://luxpowertek.com/ac-coupled-acs3600/) | single | **0**, battery only | - | BAAA (other projects) |

Not an inverter: the LSP 100K is a DC converter.

## Models not in the current product list

| Model | MPPTs (strings) | Type code | Firmware | Source |
|---|---|---|---|---|
| LXP-LB-BR 5K, 10K (Brazil) | 2 (2:2) | 44 | EAAB | Brazilian data sheet and owner, [eg4 #853](https://github.com/joyfulhouse/eg4_web_monitor/issues/853) |
| SNA-ECO-BR (Brazil) | ? | - | - | Named by an owner in eg4 #853 |
| LXP Hybrid 7.6-12K, LXP Hybrid 4-6K HB, LXP SQPOD 3600 | ? | - | - | Old product pages without a data sheet |

## Notes

1. The owner in [eg4 #612](https://github.com/joyfulhouse/eg4_web_monitor/issues/612) calls the unit a GEN2-LB-EU 3.6K, the portal calls it GEN-LB-EU 3.6K. We don't know whether both generations report 20.
2. The LXP 3.6K in [eg4 #767](https://github.com/joyfulhouse/eg4_web_monitor/issues/767) reads 0 in register 19, so the type code can't identify it. Its firmware code can: `AAAA` is the LXP 3-6K in two other projects as well.
3. Luxpower and EG4 publish the same firmware for the LXP-LB-US 12K and the EG4 18kPV ([lxp-firmware](https://github.com/jsharkey/lxp-firmware/blob/main/docs/54-luxpower-vs-eg4-firmware.md)). 18kPVs that report 44 instead of 2092 exist (eg4 #728).
4. The data sheet contradicts itself: "2 (2:2)" in one row, one string per MPPT in another. The MPPT count is the same in both.
5. The LiteStor sheet says "3 MPPTs with 6 strings" on page 1 and 1:1:1 in the table.
6. LXP-LB-EU 12K units with FAAB-2525 report code 12; a unit with FAAB-2A2B reports 2060 (`0x080C`). The owner of the latter identifies it as a US EG4 18kPV, while the EG4 monitor portal labels it LXP-LB-EU 12K and reports 16kW. The available data does not establish a general high-byte mask.

"Other projects" are the tables in [luxmodbus](https://github.com/totaldebug/luxmodbus/blob/main/src/luxmodbus/registers.py), [LuxPower-Advanced](https://github.com/andrew867/LuxPower-Advanced/blob/master/custom_components/luxpower/const.py) and lxp-firmware. We have no unit of our own that confirms them.

## Telling two MPPTs from three on codes 44 and 2092

The type code is not enough: 44 covers the LXP-LB-BR (two) and some 18kPVs (three), 2092 covers the EG4 12kPV (two, by [EG4's data sheet](https://bigbattery.com/wp-content/uploads/2025/02/EG4%C2%AE-12kPV-Spec-Sheet.pdf)) and the 18kPV (three).

The firmware code separates every unit we have a record of:

| Firmware | Models seen | MPPTs |
|---|---|---|
| EAAB | EG4 12kPV, LXP-LB-BR 10K | 2 |
| FAAB, fAAB | EG4 18kPV, FlexBOSS18, FlexBOSS21, LXP-LB-EU 12K | 3 |

This is a pattern, not a proof. One entry disagrees: [DEVICE_TYPES.md](../DEVICE_TYPES.md) lists an 18KPV with EAAB-2525, but the only 18KPV dump here has fAAB-2525 with the same `HOLD_MODEL`, so that row is probably a mistake. The GEN-LB-US models are the most useful test, because the same name comes with two and with three MPPTs.

## What the code does today

- **12kPV:** two, by its type code 2092 and power rating 2 in `HOLD_MODEL` (`POWER_RATING_PV_STRING_COUNT`). If the rating can't be read, it counts as an 18kPV with three.
- **18kPV and FlexBOSS:** three.
- **12000XP:** the library says three, the Home Assistant integration corrects it to two.
- **All others:** three. That is wrong for every other two-MPPT model above, which shows a PV3 that doesn't exist. The GEN-HB-US 25K would be missing three.
