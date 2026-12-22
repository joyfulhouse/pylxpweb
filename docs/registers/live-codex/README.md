# EG4 register observations, 2026-12-21 Pacific

**H20 agrees with the model-specific enumeration on both observed hybrids. The proposed BR high-byte rule remains inferred.** The cloud returned the same little-endian word in a one-register read and in the first 127 words. HA showed the labels below throughout the available half-hour history. The hybrid integration can share cloud data, so these labels are a consistency check.

| Device | Model and cloud firmware | H19 | H20 decimal and hex | Cloud field | HA |
|---|---|---|---|---|---|
| A | EG4 18KPV fAAB-2727 | 2092 | 0 / 0x0000 | HOLD_PV_INPUT_MODE = 0 | NO PV |
| B | EG4 FlexBOSS21 FAAB-2727 | 10284 | 4 / 0x0004 | HOLD_PV_INPUT_MODE = 4 | PV1 & PV2 |
| G | GridBOSS IAAB-1600 | 50 | 2 / 0x0002 | MIDBOX_HOLD_SMART_PORT_MODE = 2 | AC Couple, Unused, Unused, Unused |

The [#799 excerpt](https://github.com/joyfulhouse/eg4_web_monitor/pull/799#issuecomment-7921755601) agrees with [LuxPower's protocol, PDF pages 24-25](https://github.com/OwlBawl/Luxpower-Modbus-RTU/blob/883f1ace16125878805aeb326519eecebd8e62ab/ModBus_protocol_updated_on_2025.06.14.pdf). Its H20 bit column is blank. The two-input table uses 0-4, the 12KHybrid table 0-7 and TriP 6-20k uses 0-4 for string topology. For example, 4 means separate inputs, PV1 plus PV2, or all three in parallel respectively. Neither observation distinguishes every variant. Both hybrids have H19 low byte 44 despite different models. Their named ODM is 4 and machine types are 0 and 1 respectively.

The [BR report](https://github.com/joyfulhouse/eg4_web_monitor/issues/798) associates No PV and an acknowledged request for 0 with 512 (0x0200) on readback. Bit 9 is set. Masking to eight bits or three bits would both give 0. Neither our devices nor the report establish a field boundary, the function of bit 9 or whether preserving it would be correct. Keep the full value available for diagnostics. There is no basis here for a masked write. G has its own four two-bit port fields. Its cloud BIT_MIDBOX_SP_MODE_1 through _4 were 2, 0, 0, 0.

## Reading the tables

| Table | Scope | What the values mean |
|---|---|---|
| [Holding](holding.csv) | 2,091 device and address pairs. A and B H0-849, G H0-317 and H2032-2104 | Unsigned cloud frame word, main names and keys, named values, HA, grade and comparison labels. Single means an isolated address request. Window means a candidate key also appeared in the enclosing block. |
| [Bit fields](bits.csv) | 128 fields | Extraction using main's field widths, plus G H20. The H179 and H233 candidate spellings reflect the observed decoder. Matching values do not uniquely identify a bit. |
| [Inputs](input.csv) | 1,252 rows. A and B I0-499, G I0-131 plus Opus candidate addresses | Current cloud runtime and energy numbers as returned. The separate historical column contains only individual words from the public [prior probe](https://github.com/joyfulhouse/eg4_web_monitor/blob/2b19749610631ac1a9b6f2b15e944ae67fc4c687/docs/reference/firmware/re/REGISTER_MAP_LIVE_PROBE.md). A 32-bit field starts at the listed address. |
| [Battery inputs](battery.csv) | 264 rows. Four 30-word slots per inverter at I5002-5121 | Three batteries per inverter supplied data. Addresses use cloud list order as a candidate logical slot. Physical order is unverified. Packed byte fields share an address. |
| [Key differences](key-differences.csv) | Single-address comparisons | Every missing main or snapshot key tested, with the keys actually returned. Packed local aliases often differ by design. |
| [Legacy constants](legacy.csv) | 178 constants | Parallel comparison of main's constant names with the typed definitions and the two research maps. |

A blank means unobserved, unassigned or inapplicable. Zero is an observation. Withheld regions cover identifiers, addresses, the clock, and opaque extended blocks. Battery identity values are excluded. All field names are generic. The HA columns give the integration key, current state with units, count of retained history states and numeric minimum and maximum or distinct labels. A single value may be the recorder's initial state. Sampling was sequential and the cloud can lag HA. Differences between changing values cannot establish an encoding error.

| Grade | Holding | Input | Battery | Scope of claim |
|---|---:|---:|---:|---|
| live-confirmed | 36 | 0 | 0 | A retained one-word frame and its named response agree with the wider frame at that address. Confirms the observed response association only. |
| cloud-correlated | 605 | 200 | 102 | A named value joins to a candidate address, using a separate read, a block or a runtime field. |
| vendor-documented | 98 | 302 | 0 | A protocol row exists, with no stronger live association retained. Applicability varies by family. |
| inferred | 1352 | 750 | 162 | Unconfirmed, conflicting or unknown. Blank inferred rows explicitly show coverage gaps. |

The other maps require transitions for their live-observed grade. **No transition was induced or established here.** Even a live-confirmed response can include irrelevant cross-family aliases. Grades apply to the observed association, never to write safety, all possible values, or every label printed beside it.

## Method and limits

- Used existing cloud and HA integration credentials on server0. Read cloud device info, runtime, energy, battery and MID data and remoteRead parameters. Decoded base64 valueFrame only after checking the requested start, count and two bytes per word. The two inverter blocks covering H500-723 also agreed with four 56-word reads. All 224 words were zero on both inverters.
- Read HA entity registry, states and 30 minutes of recorder history for existing entities. Matched by identity in memory. A and B reported hybrid Modbus TCP, G hybrid Wi-Fi dongle. No direct connection, service call, setting change, restart or reload was made. There is no fresh local FC03 or FC04 capture. For input registers the numeric API fields are already processed and can differ from the wire scale.
- Compared [pylxpweb main at 7f2565c](https://github.com/joyfulhouse/pylxpweb/tree/7f2565c/src/pylxpweb/registers) including 155 inverter holding, 224 weekly, 143 inverter input, 92 GridBOSS input and 21 battery definitions with [Codex #449 at e77a693](https://github.com/joyfulhouse/pylxpweb/tree/e77a693/docs/registers/codex) and [Opus #450 at 431ce85](https://github.com/joyfulhouse/pylxpweb/tree/431ce85/docs/registers). Codex incorporated this H20 observation after its initial survey. It counts as one observation here.
- The Codex column indexes vendor and firmware claims across variants. Its vendor references use the source key in [the report](https://github.com/joyfulhouse/pylxpweb/blob/e77a693/docs/registers/codex/REPORT.md), including L for the LuxPower PDF and E for EG4. The Opus column is its preferred hybrid or GridBOSS label, sometimes only one field of a larger word. Block joins reuse the maps' candidate keys. Single reads independently test the address. Current API numbers and HA values were collected separately from both maps.
- Reviewed the published [hybrid EPS firmware trace](https://github.com/joyfulhouse/eg4_web_monitor/blob/2b19749610631ac1a9b6f2b15e944ae67fc4c687/docs/reference/firmware/HYBRID_EPS_REGISTERS.md), [off-grid generator trace](https://github.com/joyfulhouse/eg4_web_monitor/blob/9f6d6e23aed1add1b1b840fb8dc7b9b0ed81d6bf/docs/reference/firmware/OFFGRID_GENERATOR_REGISTERS.md) and [firmware read blocks](https://github.com/joyfulhouse/eg4_web_monitor/blob/2b19749610631ac1a9b6f2b15e944ae67fc4c687/docs/reference/firmware/re/REGISTER_MAP_FROM_FIRMWARE.md). The DSP block covering H18-29 proves no H20 mask. No BR binary or matching BR device was available.

See [disagreements and packed fields](DISAGREEMENTS.md) for the address-by-address interpretation.
