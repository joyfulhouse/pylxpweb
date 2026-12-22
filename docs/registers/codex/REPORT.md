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
