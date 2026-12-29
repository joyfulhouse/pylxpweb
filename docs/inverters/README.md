# Register Map Documentation

This directory contains human-readable register map documentation for various Luxpower/EG4 inverter models.

> **These are portal dumps, not proof of what a register does.** The portal uses one shared list of names for all inverters and prints them for a GridBOSS too. A name on a page shows what the portal assumes. For example, it names H233 on a 12000XP, whose firmware rejects that register. [../registers/FAMILIES.md](../registers/FAMILIES.md) compares the models, and [../registers/REGISTERS.md](../registers/REGISTERS.md) grades the evidence.

[LUXPOWER_MODELS.md](LUXPOWER_MODELS.md) lists every Luxpower model with its number of PV inputs and the type codes we know.

## Available Register Maps

### Example Register Maps (Sanitized)

These are sanitized example register maps with generic serial numbers for reference:

#### 18KPV (LXP 18K-Hybrid Gen4)
- **File**: [`18KPV_example.md`](18KPV_example.md)
- **Device Type Code**: 2092
- **Serial Number**: 1234567890 (Example)
- **Register Ranges**: 0-274
- **Total Parameters**: 488

#### GridBoss (Example)
- **File**: [`GridBoss_example.md`](GridBoss_example.md)
- **Device Type Code**: 50
- **Serial Number**: 0987654321 (Example)
- **Firmware**: IAAB-1300
- **Register Ranges**: 0-380, 2032-2158
- **Total Parameters**: 579

### Community Contributed Register Maps

Real device data contributed by users (serial numbers masked):

#### FlexBOSS21
- **Files**: [`FlexBOSS21_45XXXXXX59.md`](FlexBOSS21_45XXXXXX59.md), [`FlexBOSS21_45XXXXXX59.json`](FlexBOSS21_45XXXXXX59.json)
- **Device Type Code**: 10284
- **Firmware**: FAAB-2525
- **Dongle Version**: V2.06
- **Register Ranges**: 0-274
- **Total Parameters**: 490
- **Contributed via**: [Issue #79](https://github.com/joyfulhouse/pylxpweb/issues/79)

#### GridBOSS
- **Files**: [`GridBoss_43XXXXXX85.md`](GridBoss_43XXXXXX85.md), [`GridBoss_43XXXXXX85.json`](GridBoss_43XXXXXX85.json)
- **Device Type Code**: 50
- **Firmware**: IAAB-1600
- **Dongle Version**: V2.06
- **Register Ranges**: 0-380, 2032-2158
- **Total Parameters**: 582
- **Contributed via**: [Issue #79](https://github.com/joyfulhouse/pylxpweb/issues/79)

#### SNA12KUS (12000XP)
- **Files**: [`SNA12KUS_52XXXXXX68.md`](SNA12KUS_52XXXXXX68.md), [`SNA12KUS_52XXXXXX68.json`](SNA12KUS_52XXXXXX68.json)
- **Device Type Code**: 54
- **Register Ranges**: 0-274
- **Total Parameters**: 488

#### LXP-EU 12K
- **Files**: [`LXPEU12K_43XXXXXX13.md`](LXPEU12K_43XXXXXX13.md), [`LXPEU12K_51XXXXXX57.md`](LXPEU12K_51XXXXXX57.md)
- **Device Type Code**: 12
- **Register Ranges**: 0-274

#### LXP-LB-EU 12K
- **Files**: [`LXPLBEU12K_44XXXXXX01.md`](LXPLBEU12K_44XXXXXX01.md), [`LXPLBEU12K_44XXXXXX01.json`](LXPLBEU12K_44XXXXXX01.json), [`modbus/LXPLBEU12K_44XXXXXX01_modbus.json`](modbus/LXPLBEU12K_44XXXXXX01_modbus.json)
- **Device Type Code**: 2060
- **Firmware**: FAAB-2A2B
- **Register Ranges**: 0-366
- **Total Parameters**: 531
- **Modbus capture**: 400 input and 300 holding words; holding serial words 2-6 and input serial words 115-119 are redacted in the checked-in copy

#### LXPUS810K
- **Files**: [`LXPUS810K_43XXXXXX94.md`](LXPUS810K_43XXXXXX94.md), [`LXPUS810K_43XXXXXX94.json`](LXPUS810K_43XXXXXX94.json)
- **Device Type Code**: 44
- **Firmware**: EAAB-2626
- **Probably an LXP-LB-BR 10K.** The portal calls it "LXP-US 8-10K", but its masked serial and firmware match a unit whose owner calls it an LXP-LB-BR ([Issue #121](https://github.com/joyfulhouse/pylxpweb/issues/121))

> **Note**: Example register maps are sanitized with generic serial numbers.
> Community contributions have serial numbers masked (e.g., `45XXXXXX59`) for privacy.
> To generate register maps for your own devices, use the utilities described in the "Generating Register Maps" section below.

## Table Format

Each register map follows the same format:

| Column | Description |
|--------|-------------|
| **Register** | The register address or range (e.g., `15` or `12-14`) |
| **Start** | Starting address where data actually begins |
| **Length** | Number of registers containing data |
| **Parameters** | Parameter name(s) - multiple params separated by `<br>` |
| **Sample Values** | Example value(s) from the device - aligned with parameters |

### Special Notations

- **Single register**: Shown as just the number (e.g., `15`)
- **Register range**: Shown as `start-end` (e.g., `12-14` for a 3-register block)
- **Empty registers**: Shown as separate rows with `<EMPTY>` parameter
  - Single empty: `| 11 | 11 | 1 | <EMPTY> | - |`
  - Multiple empty: `| 17-18 | 17 | 2 | <EMPTY> | - |`
  - These appear before the actual data row for that block

For registers with multiple parameters, all parameters are listed in a single row using `<br>` tags for line breaks within the table cells.

## Metadata

Each file includes comprehensive metadata:
- Discovery timestamp
- Device serial number and type
- Base API URL used
- Input register ranges scanned
- Statistics (total blocks, parameters, etc.)

## Usage

These markdown files are ideal for:
- Understanding device register layouts
- Planning parameter reads. Do not plan writes from them: units, limits and value meanings differ between models
- Comparing register maps across device types
- API client development reference
- Home Assistant integration development

## Generating Register Maps

To generate new register maps:

1. **Discover registers** (produces JSON):
   ```bash
   uv run python utils/map_registers.py -s <serial> -r <start>,<length>
   ```

2. **Convert to markdown** (produces MD):
   ```bash
   python3 utils/json_to_markdown.py <input.json> <output.md>
   ```

See [`../../utils/README.md`](../../utils/README.md) for detailed instructions.

## Contributing

To contribute register maps for new device types:
1. Run the register mapper on your device
2. Generate the markdown documentation
3. Submit a pull request with both JSON and MD files
4. Include device model and firmware version

## Notes

- Sample values are from live devices and may vary by configuration
- Register maps may change with firmware updates
- Some parameters may be read-only or require specific conditions to modify
- GridBoss devices have additional register ranges (2032+) for smart load management

## Related Documentation

- [API Documentation](../api/LUXPOWER_API.md) - Luxpower API reference
- [Utilities](../../utils/README.md) - Register mapping tools
- [Parameter Reference](../PARAMETER_REFERENCE.md) - Parameter ID reference
