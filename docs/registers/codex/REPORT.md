# Independent Modbus register survey

## H20 on LXP-LB-BR

**The published mode is a model-dependent enumeration. The wire layout on EAAB-2A2B remains unknown.** Keep the entire word visible and refuse to write an unrecognized value. A mask of 0xff, a mask of 7, and subtracting a constant 512 all yield zero on the only anomalous example. None has predictive evidence here. Even 513 paired with PV1 would fit all three. Bit 9 is set in 0x0200. Assigning that bit a function, treating it as padding, or preserving it during a write all require more evidence.

I checked the [reporter's excerpt](https://github.com/joyfulhouse/eg4_web_monitor/pull/799#issuecomment-7921755601) against the [Shenzhen Lux Power Technology protocol](https://github.com/OwlBawl/Luxpower-Modbus-RTU/blob/883f1ace16125878805aeb326519eecebd8e62ab/ModBus_protocol_updated_on_2025.06.14.pdf) (L, cover 2025/6/13, PDF pages 24-25, printed 18/41 onward). The text and page break agree. H20's bit column is blank. The neighboring H21 explicitly numbers bits. The history records a V01 change to H19 and H20 without defining a BR high byte. The [EG4 18KPV-12LV protocol](https://www.dth.net/solar/luxpower/modbus/EG4-18KPV-12LV-Modbus-Protocol.pdf) (E, table 8 p14) also gives the first two variants.

| Vendor scope | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| Two inputs | none | PV1 | PV2 | parallel | separate | - | - | - |
| 12KHybrid | none | PV1 | PV2 | PV3 | PV1+2 | PV1+3 | PV2+3 | all |
| TriP 6-20k (L) | independent strings | parallel 1+2 | parallel 1+3 | parallel 2+3 | parallel all | - | - | - |

L excludes AC storage from the variable in the first description. Neither table binds a row to BR, EU or US firmware. A three-input presence bitmap would encode PV3 alone as 4, in conflict with the documented 3. GridBOSS H20 has a different namespace entirely.

[Issue 798](https://github.com/joyfulhouse/eg4_web_monitor/issues/798) reports a portal label of No PV, an acknowledged request for 0 and a dongle readback of 512. [PR 799](https://github.com/joyfulhouse/eg4_web_monitor/pull/799) identifies type 44 and EAAB-2A2B. The logs use a US model label while the reporter identifies BR in the portal. Treat this as one reported association. There is no synchronized cloud numeric observation, independent nonzero mode or demonstrated transition. A stale portal, normalized server value or mismatched model classification remains possible.

The [inverter dumps](../../inverters/) show named H20 values 1 on both LXPEU12K examples, 0 on LXPUS810K, 4 on SNA12KUS, 0 on 12KPV, 4 on the 18KPV example, 4 on FlexBOSS18 and 0 and 7 on FlexBOSS21. These are decoded parameter strings. They cannot bound the raw word. The historical local probe in eg4_web_monitor docs/reference/firmware/re/REGISTER_MAP_LIVE_PROBE.md has H20 values 0 and 4. Matching numbers across snapshots do not establish a transition.

A byte swap would yield 2, which is PV2 in both non-TriP enums. That does not explain No PV. E p7 and L p9 describe 01 02 as 0x0201 and 01 02 03 04 as 0x04030201. The dongle parser already unpacks little-endian 16-bit register payloads (`transports/dongle.py`, response extraction). Do not apply that conversion again to a register integer returned by a transport. The HA select in `select.py` uses the 12KHybrid ordering for recognized inverter values. Its label alone cannot identify the protocol variant.

### Cloud frame cross-check

The separate live researcher compared little-endian words from cloud `remoteRead(20,1)` and `remoteRead(0,127)` with the named response fields and HA labels. H19 comes from the longer read. The HA installation uses hybrid mode, so its labels may rely on the same decoder. Firmware below is cloud-reported. Synchronized local register samples were unavailable.

| Device | H19 | H20 | Named cloud value | HA label |
|---|---|---|---|---|
| 18KPV fAAB-2727 | 0x082C | 0x0000 | HOLD_PV_INPUT_MODE = 0 | NO PV |
| FlexBOSS21 FAAB-2727 | 0x282C | 0x0004 | HOLD_PV_INPUT_MODE = 4 | PV1 & PV2 |
| GridBOSS IAAB-1600 | 0x0032 | 0x0002 | MIDBOX_HOLD_SMART_PORT_MODE = 2, BIT_MIDBOX_SP_MODE_1 through 4 = 2, 0, 0, 0 | AC Couple, Unused, Unused, Unused |

Both inverter words at H19 have low byte 44. That byte alone cannot distinguish these models or identify BR. The H20 observations agree with the 12KHybrid labels, though the two-input scheme also allows 0 (none) and 4 (separate). Neither inverter exercises a high H20 bit. GridBOSS port 1 agrees with the low two-bit field. These are single-state comparisons, graded community-only. The BR conclusion is unchanged.

### Other observations on these builds

I compared the published RR tables with the independently pushed map. The YAML includes selected isolated holding reads, the H19/H20 cross-check and named runtime comparisons. Selected cloud fields are strings to preserve leading zeros. A key can be missing from a single-address response while still present in a cached block. Neither its absence nor the returned aliases establish hardware support. No RR observation raised a hardware grade.

| Addresses | Assessment for the two hybrids unless stated |
|---|---|
| H19, H21/22/26 | H19 differs by bit 13, consistent with the machine-type fields 0 and 1. Both show ODM 4. No unique mask follows. The H21 decoder returns more flags than bits. H26 on the 18KPV gives 2520 and 252 V plus LSP flags. Treat these as overlays. |
| H59-62, H64 | Named fields favor reactive command type, active percent, reactive percent and PF respectively. H61 is 100 despite the protocol range. H64 uses HOLD_CHARGE_POWER_PERCENT_CMD in the isolated read. |
| H66/74/82/103 | H66 is zero, which leaves its scale unresolved. The other three give raw 10/120/160 and named 1/12/16 on both units. HA on the 18KPV reports kW. This supports 100 W steps, including H103 despite the percent key. |
| H68-73 and other windows | Single-address responses include both hour and minute. H210 = 0x3B14 gives 20:59, H257 and H270 = 0x3B17 give 23:59. This supports the packed interpretation. All-zero weekly blocks give no such test. |
| H90/91, H99-104 | The 240 and 60 words fit engineering units and exceed the proposed select indices. H99/100 support decivolts. H101/102 show 250 A above the stated 140 A limit. H104 zero remains unresolved. |
| H110/112/120 and H148-166 | H110 = 1056 fits bit 10. The other set bit is ambiguous. H112 returns role 2 on the 18KPV and 1 on FlexBOSS21. Zero values at H120 and several battery fields cannot prove a working mode or acceptable lower bound. |
| H176/177/202/228 | Named values are one tenth of raw. H176 = 65535 may be a sentinel. |
| H179, H218/219/229, H233/234 | H179 = 4168 and PV sell enabled support the EG4 bit 3 interpretation, with bits 6 and 12 also set. LSP and smart-port aliases overlap other settings. H233 = 4096 fits sporadic charge. Neither isolated H234 response supplied the SNA key from the snapshot union. |
| I4, I21/22, I72-75, I81/82/98 | Runtime values support tenths for battery voltage and BMS current limits. The reported S/T values are implausible as voltages. Auto-test versus current at I72-75 remains unresolved. I98 runtime values fit hundredths of an amp approximately. Sequential HA readings cannot settle the local divisor. |
| GH224/225/227/229/230/2101 and GI18-25 | GridBOSS GH227 gives 120 on both cloud paths, with time unit unknown. GH229 = 256 fits port 1 AC coupling. GH230 = 15450 gives 90/60 for start/end SOC. Zero at GH224/225/2101 is inconclusive. The eight smart-load current names are cloud candidates only. |

## Coverage and interpretation

[register-map.yaml](register-map.yaml) is a claim index for review. It is unsafe to generate controls or polling plans from it. The survey covers the local register definitions at the pins below, additional addresses in the public protocol and named cloud blocks. Gaps remain, including undocumented words and applicability to particular builds. No assumption of contiguity on real equipment is needed.

| Space | Family | Words with a lead | Excluding cloud-only, weekly-only and isolated constants | With a traced or paired claim | Unassigned |
|---|---|---:|---:|---:|---:|
| H | EG4_HYBRID | 484 | 248 | 2 | 366 |
| H | EG4_OFFGRID | 479 | 248 | 7 | 371 |
| H | LXP (BR/EU/US candidates) | 484 | 248 | 0 | 366 |
| I | EG4_HYBRID | 326 | 326 | 11 | 296 |
| I | EG4_OFFGRID | 326 | 326 | 27 | 296 |
| I | LXP (BR/EU/US candidates) | 326 | 326 | 0 | 296 |
| GH | GridBOSS | 241 | 101 | 3 | 150 |
| GI | GridBOSS | 116 | 116 | 0 | 16 |

Each word counts once per family and space. These are research leads. A generic protocol entry contributes to all three inverter columns even if it only applies to certain models. The only regional LXP dump groups are LXPEU12K and LXPUS810K. **None of the LXP leads has been verified for BR by extension.** A block contributes its starting address only. Expand explicit multiword fields and battery repeats, union the addresses and exclude unknown claims. Subtract that set from each inclusive window for the gap lists. The fourth column also excludes D, RR, S and isolated constants. The fifth counts words with at least one claim in either of the two strongest grades.

| Space | Words with a lead (union) | Gaps | Firmware-confirmed | Live-observed | Vendor-documented | Community-only | Inferred | Unknown claims |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| H | 484 | 366 | 8 | 3 | 234 | 585 | 228 | 3 |
| I | 326 | 296 | 38 | 0 | 213 | 178 | 12 | 0 |
| GH | 241 | 150 | 0 | 4 | 0 | 439 | 0 | 0 |
| GI | 116 | 16 | 0 | 0 | 0 | 100 | 0 | 0 |

The last six columns count individual claims across all families once, including concurrent or conflicting claims at one address. There are 1,061 record starts and 2,045 claims. Unknown regional H20 layouts are explicit claims. Other unmapped words appear as unknown ranges separately. Missing properties of individual claims are also unknown. No claim about a single bit promotes its neighbors.

### Reading the YAML

- H and I are inverter holding and input spaces. GH and GI are GridBOSS equivalents. Addresses are zero-based decimal integers. Function 3 reads holding words and function 4 reads inputs. The historical FAAB probe bounds the inverter survey at H0-849, I0-499 and I5000-5121 including header candidates. GridBOSS windows encompass the integration and dump addresses. Outside these windows the status is unknown.
- The enclosing family list gives the search scope. Narrow it by `models`, `model`, `firmware`, `restriction` and `snapshots` where present. Unspecified build support remains unknown. The snapshot labels group like model/firmware strings without preserving device identity. A cloud key belongs to the reported block. A block length gives neither a local width nor a bit offset. Lists of cloud keys carry no bit ordering.
- Apply top-level defaults to missing properties. Each word is 16 bits. `words` includes the start. Repeats start at that address plus index times stride, with index starting at zero. `scale` multiplies raw values, after extracting and sign-extending where applicable. A formula takes precedence. Missing sign, scale, unit or bounds give no constraint. Library bounds and printed ranges retain the scope of the original definitions. They are unsuitable as safety limits.
- `fields` maps bit numbers or inclusive ranges, least significant bit first. `lsb` and `bits` identify a field. For C layouts, `widths` overrides the default single bit at the indicated offset. Enumerations in arrays use zero-based indexes. A null or absent code has no established meaning. `components` lists constituents with unresolved positions. Source references are space-separated. `needs` resolves through `evidence_needed`.
- R is a read observation or the read-only input class. RW-class is L's general holding class (FC03/06/16), with individual acceptance unknown. Definition flags describe library metadata, including weekly definitions with no runtime path. R-path and RW-path describe software exposure. Cloud_R is a named cloud read. RW-trace is firmware writer evidence. RW-tested describes an existing scoped test. A question mark leaves access unresolved. No access value authorizes a write.

### Method and source key

I inspected the two default-branch trees independently, extracted address/field tuples and parameter resolvers, and compared them against the tables in the PDFs and historical issue evidence. I kept conflicting claims separate. Scope pins are [pylxpweb 7f2565c](https://github.com/joyfulhouse/pylxpweb/tree/7f2565c05af222445fc75989b47a0accbb54632d/src/pylxpweb) and [eg4_web_monitor ae33680](https://github.com/joyfulhouse/eg4_web_monitor/tree/ae33680f5c58fa49f7381db94159e227a77a081e). I checked YAML parsing, unique starts, bit bounds, family filtering and that expanded words and gaps partition each window. Only parameter names, model and firmware groups and selected non-identifying readings are retained.

| Key | Source and limits |
|---|---|
| L, E | Vendor documents linked above, identified by PDF page number. L includes revision history through V23. SHA-256 of L is `95700647e912b316172c034118668986036f4d793327271c4f576ea4f5b8b848`. E is `21d4d2083d4fce97e43e614dbe9ce73039b83e8bb5a604debc47f62425536fb5`. These are mirrored documents. I used L tables 7 and 8 as the main protocol baseline and checked the H20 row against E and a [second EG4 copy](https://github.com/galets/eg4-modbus-monitor/tree/cf048b8a651f90600b0f0d5b57621c5db7879ed6/doc). No PDFs, screenshots, external code or full document text are redistributed. |
| H, I, B, G, S | pylxpweb `registers/` modules inverter_holding, inverter_input, battery, gridboss, scheduling. I retained field tuples before building address indexes. S generates H500-723 for four weekly schedules. The library does not poll these. The FAAB probe found apparent mirrors within the range. Treat the physical layout as inferred. |
| C, F, P | pylxpweb `constants/registers.py` including the named resolver and schedule configuration, `constants/fault_codes.py` bit labels and `devices/inverters/_features.py` model decoding. C also has incompatible legacy constants, e.g. alternate H0-10 and two-word PV power at I6. Prefer the active decoder when describing software. |
| D | Non-example Markdown block tables in `docs/inverters` grouped by model and reported firmware. The 18KPV and GridBoss example files were excluded from the index. Parameter aliases and unrelated LSP keys can coexist in a block. |
| Bridge, Poldim | [lxp-bridge register notes](https://github.com/celsworth/lxp-bridge/blob/6d6fceed04e8ba19da977094c1f5a1198b7658bb/doc/LXP_REGISTERS.txt) identify H20 and call out H21/H110 masks. [EG4-Inverter-Modbus](https://github.com/poldim/EG4-Inverter-Modbus/tree/2f4858b2bfa530ce24658c8d7e22896809880cbc/custom_components/eg4_inverter_modbus) reads a uint16 in hub.py and supplies the eight labels in const.py. No BR mask is established. |
| RR | Redacted read-only cloud and HA observations supplied by the separate Codex live researcher on 2026-12-21. [Published comparison](https://github.com/joyfulhouse/pylxpweb/blob/bad771df981b565ef5feaca78823cc6d2728e00e/docs/registers/live-codex/README.md), [holding frames](https://github.com/joyfulhouse/pylxpweb/blob/bad771df981b565ef5feaca78823cc6d2728e00e/docs/registers/live-codex/holding.csv), [runtime fields](https://github.com/joyfulhouse/pylxpweb/blob/bad771df981b565ef5feaca78823cc6d2728e00e/docs/registers/live-codex/input.csv) and [116 missing-key cases](https://github.com/joyfulhouse/pylxpweb/blob/bad771df981b565ef5feaca78823cc6d2728e00e/docs/registers/live-codex/key-differences.csv). |
| W, MB, M | eg4_web_monitor [hardware ledger](https://github.com/joyfulhouse/eg4_web_monitor/blob/ae33680f5c58fa49f7381db94159e227a77a081e/llmwiki/40-hardware/registers.md), [GridBOSS integration fields and recorded deltas](https://github.com/joyfulhouse/eg4_web_monitor/blob/ae33680f5c58fa49f7381db94159e227a77a081e/custom_components/eg4_web_monitor/const/midbox.py), and `docs/reference/MODBUS_DOCS.md` on I81/82. |
| FO, FH, FG, Probe | Under the pinned [firmware directory](https://github.com/joyfulhouse/eg4_web_monitor/tree/ae33680f5c58fa49f7381db94159e227a77a081e/docs/reference/firmware), OFFGRID_EPS_REGISTERS.md, HYBRID_EPS_REGISTERS.md, OFFGRID_GENERATOR_REGISTERS.md and re/REGISTER_MAP_LIVE_PROBE.md respectively. |
| # | eg4_web_monitor issues or PRs by number. [#570 trace findings](https://github.com/joyfulhouse/eg4_web_monitor/issues/570#issuecomment-5273044579) and [#569 image provenance](https://github.com/joyfulhouse/eg4_web_monitor/pull/569#issuecomment-5273044416) cover the analyzed CEAA and CCAA images only. |

**Evidence rules.** Firmware-confirmed means an existing build-specific static trace supports the particular claim. A handler load can confirm the data source without confirming a physical unit. For example, FG follows I123 through the CEAA dispatch to 0x0801E9CA and RAM 0x2000D70A. FH follows I132 through both cases to counter storage at 0x2000D088. I checked the published traces and constraints. No matching raw inverter image was present in the reviewed trees and I did not independently disassemble a new image. I found no usable public BR image. A probe table with inferred names alone earns no firmware grade.

Live-observed requires an attributable change of a known cloud or portal setting mirrored by the local raw field on the same unit. Historical traces count. The new RR snapshots lack a transition and independent local raw confirmation. Vendor-documented describes the specified protocol only. Community-only covers software, dumps, single-path reports and incomplete correlations. Inferred denotes extrapolation. Unknown has no defensible decode. The rule applies to each claim separately.

## Conflicts that affect users

- [#476](https://github.com/joyfulhouse/eg4_web_monitor/issues/476) records H110 moving 1056 to 17440 and back on an 18kPV. XOR is 16384, bit 14. Bit 8 stayed fixed. The named Take Load Together transition to 32 isolates bit 10. L assigns distinct 12K meanings to several positions. W also records H179 bit 15 with cloud and local restore. I kept the bit 3 delta at community grade because the quoted ledger entry is less explicit about both paths.
- [#766](https://github.com/joyfulhouse/eg4_web_monitor/issues/766) and [#769](https://github.com/joyfulhouse/eg4_web_monitor/pull/769) establish packed H68 on a specific 15 kW revision. 0x1E0E gives 14 hours and 30 minutes. No paired cloud observation was possible. The library's split hour/minute field names disagree with this and the packed schedule path. The test does not cover other windows, families or charging behavior.
- [#558](https://github.com/joyfulhouse/eg4_web_monitor/issues/558) explains why matching readback can still target the wrong field. The later #570 evidence pins off-grid H158-161 writer checks and consumers on the cited images. It leaves live local efficacy open. H161 cannot substitute for grid-tied H67. On those off-grid images H21 bit 7 is stored but inert for AC charge. H66 has a storage limit of 100 and an unresolved consumer. H233 is rejected on the traced CEAA build. CCAA propagates only bits 1 and 2 to the DSP.
- L gives percent for H66/74/82/103. The EG4 implementation reports 100 W steps. L gives 0.01 A for I81/82 while the FlexBOSS example supports 0.1 A. L itself conflicts on I172/173 word order and prints an impossible bit 16 for I113. Validate with an independent meter or display over multiple values and a counter rollover before transferring these decodes.
- FO and FG show composite I21/22, genuine apparent power at I25/131/132 and a 1 Hz I123 counter on ceaa-0709. FH shows an estimate at I25, directional power at I131 and a counter at I132 on FAAB-2727. The 32-bit internal conversions in the trace do not widen these wire words.
- GridBOSS smart-port modes come from GH20 in `transports/data.py`, despite the obsolete I105-108 status note at the top of G. GI104-119 carry energy pairs. GH2101 uses bits **1-4**. The MB observations isolate only some ports. [#705](https://github.com/joyfulhouse/eg4_web_monitor/issues/705#issuecomment-6883268803) compares generator settings against diagnostics. GH227 scale and GH224/225 raw encodings remain open. GH225 can start equipment. Keep generator fields diagnostic only.

## Top unknowns and bounded evidence plan

1. **BR H20 and regional applicability.** Obtain the exact EAAB-2A2B image through an authorized export or a vendor response identifying the FC03 producer, accepted field mask and upper-bit semantics. Compare with the server's H20 extraction for type 44. Repeat on identified EU and US builds before sharing a decoder. An observed high byte changing independently at a fixed portal mode would refute a fixed offset. Values with bits 3-7 varying independently would distinguish a three-bit mask from an eight-bit mask. A small number of matching labels cannot prove that preserving any high bits is safe.
2. **Safe observation.** Use only an already connected HA instance. On one unit take at most two snapshots at least one ordinary refresh and 60 seconds apart. Prefer existing diagnostic data, entity raw attributes and cached Capture Evidence output. Skip anything that would start a new device connection or refresh. Pair each with a portal label and at most one authorized named cloud parameter read of H20. Record acquisition timestamps, transport, model, firmware and decimal/hex word. Require the same unit and a time difference within 30 seconds, without an intervening change. Discard stale, synthetic, derived or cross-device pairs. Export only the selected fields under an ephemeral label. Never export whole logs or payloads.
3. **Transitions and remaining gaps.** Use historical transitions or an independently occurring change only. If there is none, leave the grade unchanged. For ambiguous schedules and gates obtain one-field deltas, a restored baseline and an independent display or physical measurement. For weekly blocks and GridBOSS gaps request a firmware-specific vendor map or a handler trace proving stride, width, bit positions, scaling and access checks. Stop on errors, contention or unknown provenance. No scans, writes, reloads, restarts, flashing or direct production gateway connections.
