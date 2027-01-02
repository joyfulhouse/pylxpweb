# CLAUDE.md — Development Guidelines for `pylxpweb`

Python async client library and local transport layer for Luxpower / EG4 solar
inverters, MID devices (EG4 GridBOSS / Luxpower PowerHub), and batteries over
Modbus TCP, serial RS485, WiFi dongle, cloud HTTP API, and Hybrid mode.

Never state the current version or test count from memory — read
`pyproject.toml` and count tests dynamically when needed.

## Single Sources of Truth

| Churning content | Canonical source |
|---|---|
| Package version, Python requirement, dependencies, extras | `pyproject.toml` |
| Release history | `CHANGELOG.md` |
| CI/CD & release provenance workflow | `.github/WORKFLOWS.md` |
| Scaling factors | `src/pylxpweb/constants/scaling.py` |
| Device type codes & model families | `src/pylxpweb/devices/inverters/_features.py`, `docs/DEVICE_TYPES.md` |
| Register definitions (holding, input, MID, battery, schedules) | `src/pylxpweb/registers/` |
| Graded register research & family comparisons | `docs/registers/REGISTERS.md`, `docs/registers/FAMILIES.md` |
| Portal OpenAPI specification | `docs/luxpower-api.yaml` |
| Direct battery RS485 protocols | `src/pylxpweb/battery_protocols/`, `docs/BATTERY_RS485_PROTOCOLS.md` |
| Energy provenance & host ownership | `docs/ENERGY_PROVENANCE.md`, `docs/MODBUS_HOST_OWNERSHIP.md` |

## Architecture & Device Hierarchy

```text
Station (Plant)
├── ParallelGroup (0..N) — Multi-inverter clusters
│   ├── MIDDevice (0..1) — EG4 GridBOSS / Luxpower PowerHub (deviceType=9, H19=50)
│   └── Inverters (1..N) — BaseInverter / GenericInverter / HybridInverter
│       └── BatteryBank — Aggregate bank metrics
│           └── Battery (0..N) — Individual battery modules (CAN / cloud / direct RS485)
└── Standalone Inverters (0..N)
```

### Package Layout (`src/pylxpweb/`)

- `client.py`, `api_namespace.py`, `endpoints/` — async HTTP API client (`aiohttp`), auto-reauth, transient retry backoff (`constants/api.py`), session injection for Home Assistant Platinum tier.
- `devices/` — object-oriented hierarchy (`station.py`, `parallel_group.py`, `mid_device.py`, `battery_bank.py`, `battery.py`, `inverters/`, `discovery.py`). Raw Pydantic models are private; callers access scaled properties.
- `transports/` — unified local & hybrid transport layer (`modbus.py`, `modbus_serial.py`, `dongle.py`, `dongle_channel.py`, `battery_modbus.py`, `http.py`, `hybrid.py`, `_register_data.py`, `_canonical_reader.py`, `timing.py`, `capabilities.py`).
- `registers/` — typed register definitions (`inverter_holding.py`, `inverter_input.py`, `gridboss.py`, `battery.py`, `scheduling.py`).
- `battery_protocols/` — direct RS485 Modbus battery decoders (`eg4_master.py`, `eg4_slave.py`, `detection.py`).
- `clock/` — clock discipline, drift analysis, codec, and guards.
- `constants/` — modular constants (`api.py`, `devices.py`, `fault_codes.py`, `locations.py`, `registers.py`, `scaling.py`).
- `device_kind.py`, `provenance.py`, `parameter_freshness.py`, `validation.py`, `models.py`, `exceptions.py`.
- `scanner/` & `cli/` — network discovery and sanitized diagnostics/collection CLIs (`pylxpweb-collect`, `pylxpweb-modbus-diag`).

## Data Scaling (Canonical Reference: `constants/scaling.py`)

| Quantity | Factor | Example raw → scaled |
|---|---|---|
| Inverter voltages (`vac*`, `vpv*`, `veps*`, `vBus1/2`) | ÷10 | `2410` → `241.0 V` |
| Battery Bank voltage (`vBat`) | ÷10 | `539` → `53.9 V` |
| Individual Battery voltage (`totalVoltage`) | ÷100 | `5394` → `53.94 V` |
| Cell voltage | ÷1000 | `3364` → `3.364 V` |
| Currents (inverter, BMS limits, MID RMS, battery current) | ÷10 | `150` → `15.0 A` |
| Frequency (`fac`, `feps`, `genFreq`) | ÷100 | `5998` → `59.98 Hz` |
| Power (active power `p*`) | ×1 | `1030` → `1030 W` |
| Temperature (inverter / battery pack) | ×1 (`0x7F` = no-BMS sentinel) | `39` → `39 °C` |
| Cell temperature | ÷10 | `255` → `25.5 °C` |
| Energy (daily & lifetime counters) | ÷10 | `184` → `18.4 kWh` |

## Register Schema & v4 Baseline + Overlay Policy

- **One baseline per device kind.** Inverter holding (`FC03`/`FC06`) and input (`FC04`) registers share a consistent address layout across inverter families; MID devices (EG4 GridBOSS / Luxpower PowerHub, `H19 == 50`) and batteries are separate device kinds with independent schemas. Nothing is inherited to or from a MID device.
- **Targeted overlays, not separate family maps.** Capture confirmed differences (unit/scale overrides like off-grid `H177` in W or `CHAA` `H115`/`H134` in 0.01 Hz, bounds, enums like `H20`, absent registers like `12000XP` `I171–I173` or `CEAA` `H233`, repurposed inputs like `I123–I126`/`I131–I132`) as minimal, evidence-cited overlays keyed by family, type code, or firmware line.
- **Single source of truth.** Avoid duplicating register names, bit layouts, scaling factors, or limits across multiple tables (see `#484`); derive local name maps, portal bindings, validation, and docs from the canonical schema.
- **Granular write safety (keep evidence grades independent of runtime access).** Inherit reviewed `ROUTINE` baseline writes across applicable inverters unless concrete evidence shows a conflict, disputed unit/enum, absent write handler, or danger-list side effect (`H11` reboot/reset, `H112` system type reboot, `H0` cascade, `H20` ambiguous enum, `H90`/`H91` non-option rejection, MID `H225` generator start). Never write raw integers to bitfield registers (`H21`, `H110`, `H179`, `H233`) without read-modify-write.
- **Hybrid routing invariant (v4):** Always **local-first with cloud fallback** for both reads and writes, except hard safety refusals (such as `WrongDeviceKindError`).
- **Standby polarity:** In the portal API `FUNC_SET_TO_STANDBY`, `True` = Normal operation and `False` = Standby; on `BaseInverter.set_standby_mode(standby: bool)`, `True` enters Standby and `False` returns to Normal. Prefer `set_operating_mode(OperatingMode.NORMAL | OperatingMode.STANDBY)`.

## Exceptions (`src/pylxpweb/exceptions.py`)

Use the actual library exception hierarchy:
- `LuxpowerError` (base)
  - `LuxpowerAuthError`
  - `LuxpowerConnectionError`
  - `LuxpowerAPIError`
  - `LuxpowerDeviceError`
  - `WrongDeviceKindError` (transport safety guard — never fall back to cloud)

## Development & Quality Gates

Requires **Python >= 3.13** and `uv`:

```bash
uv sync --all-extras --dev
uv run ruff check --fix src/ tests/ && uv run ruff format src/ tests/
uv run mypy src/pylxpweb/ --strict
uv run pytest tests/unit/ --cov=pylxpweb --cov-report=term-missing
```

Optional register-doc check (requires fetching research PR refs on a fresh clone: `git fetch origin refs/pull/{449,450,452,454}/head`):

```bash
uv run python scripts/consolidate_register_map.py --check
uv run python scripts/compare_register_families.py --check
```

## Release Process (Summary — See `.github/WORKFLOWS.md`)

1. Bump version in `pyproject.toml`, run `uv lock`, and update `CHANGELOG.md`.
2. Open a release PR and wait for `CI Success`.
3. **Merge with "Create a merge commit" — NEVER squash or rebase.** Provenance attestation requires a two-parent merge commit whose second parent is the CI-tested PR head.
4. Tag the merge commit (`vX.Y.Z`), push the tag, and publish the GitHub Release (`.github/workflows/release.yml` triggers on release `published` and publishes via OIDC).

## Security & Privacy

Never commit real serial numbers, credentials, tokens, `infoForwardUrl` `k=` query parameters, plant names/addresses, or private network details. Use synthetic placeholders (`1234567890`, `SYNTH00001`, `192.0.2.x`, `Example Station`). Always keep `--sanitize` enabled in diagnostic/collection examples.

---

**Scope boundary:** `pylxpweb` is a standalone Python library usable outside Home Assistant. Keep HA-specific entity platforms, config flows, and coordinators in `eg4_web_monitor`.
