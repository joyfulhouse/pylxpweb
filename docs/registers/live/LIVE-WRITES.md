# Live write test of H20

H20 (PV input mode) was written on one 18KPV on 2026-12-22, with the owner's permission. It was the only register written, on the only device written. It is back at its original value, 0.

## Main results

- **All values from 1 to 7 are accepted, stored and read back exactly** on firmware fAAB-2727.
- **The high byte was 0 in every read.** H20 behaves as a plain number, as [FIRMWARE.md](FIRMWARE.md) predicts for FAAB-27.
- **The FlexBOSS21 in the same parallel system did not change.** Its H20 read 4 every time.

## What this does not show

- **What each mode does to PV input.** The 18KPV has no PV connected, so nothing visible could change.
- **The local write path.** All writes went through the cloud portal. No write used a dongle or Modbus.
- **Home Assistant labels for 1-7.** The integration refreshes parameters hourly, so its label stayed "NO PV" during the test.
- **Other models or firmware.** In particular, off-grid (XP) models use different values; see [FIRMWARE.md](FIRMWARE.md#h20-location-encoding-and-meaning).
- **Values above 7.** None were sent, so the refusal of 8 and above (including 512) is known from firmware only.

## Method

1. Before the test, 14 days of history showed 0 W and at most 0.4 V on all three PV inputs of the 18KPV. The FlexBOSS21 was producing over 2 kW at the time, so the sun was up.
2. Each step read H20 on both inverters, wrote one value, and read it back three times. It then wrote 0 and read it back. The step for value 1 watched for 180 seconds, the others for 60.
3. Each write was a single portal request (`remoteSet/write`) with no automatic retry. The Home Assistant select was not used, because it can switch from local to cloud by itself.
4. Each step was set to restore 0 if it failed or was interrupted. This was never needed.

## Results

All 14 writes (seven values, seven restores) returned success. No restore had to be repeated.

| Value | Time (UTC) | 18KPV raw bytes | Portal field | After restore |
|---:|---|---|---:|---:|
| 1 | 17:45:49-17:49:30 | `01 00` | 1 | 0 |
| 2 | 17:50:42-17:52:17 | `02 00` | 2 | 0 |
| 3 | 17:53:19-17:55:07 | `03 00` | 3 | 0 |
| 4 | 17:55:40-17:57:19 | `04 00` | 4 | 0 |
| 5 | 17:57:50-17:59:57 | `05 00` | 5 | 0 |
| 6 | 18:00:31-18:01:59 | `06 00` | 6 | 0 |
| 7 | 18:02:51-18:04:41 | `07 00` | 7 | 0 |

The low byte comes first. A separate read at 18:06:11 showed 0 on the 18KPV and 4 on the FlexBOSS21. Both reported normal status, with no fault, warning or new event.

## The other inverter

Both inverters are in one parallel system, so a copied setting would have reached the FlexBOSS21, which has PV connected.

- **Before the test:** parallel data sync (`FUNC_PARALLEL_DATA_SYNC_EN`, H226) and battery sharing were off on both inverters. H20 already differed between them (0 and 4).
- **During the test:** H20 on the FlexBOSS21 was read once before, twice during and once after each value.

| Value on 18KPV | FlexBOSS21 H20 | FlexBOSS21 PV before (W) | During (W) | After (W) |
|---:|---:|---:|---:|---:|
| 1 | 4 | 2128 | 2120-2177 | 2179 |
| 2 | 4 | 2192 | 2179-2204 | 2199 |
| 3 | 4 | 2224 | 2200-2230 | 2209 |
| 4 | 4 | 2239 | 2234-2265 | 2250 |
| 5 | 4 | 2241 | 2238-2268 | 2256 |
| 6 | 4 | 2261 | 2232-2272 | 2261 |
| 7 | 4 | 2295 | 2266-2305 | 2321 |

This applies with parallel data sync off. Nothing was tested with it on.

The 18KPV was charging its battery from AC throughout. Between steps 6 and 7, while H20 was 0, its charge power fell from about 2850 W to 2000 W and the site went from importing to exporting. The cause was not checked.
