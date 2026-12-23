# CLAUDE.md - Development Guidelines for pylxpweb

**Last Updated**: 2026-02-05
**Version**: 0.6.5
**Purpose**: Guide Claude Code development in this repository

## Project Overview

**pylxpweb** is a Python client library for Luxpower/EG4 solar inverters and energy storage systems. It provides programmatic access to the Luxpower/EG4 web monitoring API with a focus on type safety, async operations, and Home Assistant integration readiness.

**Key Features**:
- Complete API coverage (authentication, discovery, runtime data, energy stats, control operations)
- Object-oriented device hierarchy (Station → ParallelGroup → Inverter → BatteryBank → Battery)
- 100% feature parity with EG4 Web Monitor HA integration
- Async/await throughout with concurrent operations
- Type-safe with mypy strict mode (Pydantic v2 models)
- Production-ready: 288+ tests, >81% coverage, zero linting errors

**Repository**: `joyfulhouse/pylxpweb`

## Quick Reference

### Device Hierarchy
```
Station (Plant)
├── Parallel Group (0-N) - Multi-inverter configurations
│   ├── MID Device (GridBOSS) - Optional, 0-1 per group
│   └── Inverters (1-N)
│       └── Battery Bank - Aggregate battery data
│           └── Batteries (0-N) - Individual battery modules
└── Standalone Inverters (0-N) - Single inverter setups
```

### Regional API Endpoints
| Region | Base URL | Use For |
|--------|----------|---------|
| US (EG4) | `https://monitor.eg4electronics.com` | EG4-branded devices (default) |
| US (Luxpower) | `https://us.luxpowertek.com` | Luxpower-branded devices (US) |
| Americas (Luxpower) | `https://na.luxpowertek.com` | Brazil, Latin America |
| EU (Luxpower) | `https://eu.luxpowertek.com` | Luxpower-branded devices (EU) |
| Asia Pacific (Luxpower) | `https://sea.luxpowertek.com` | Southeast Asia, Australia |
| Middle East & Africa (Luxpower) | `https://af.luxpowertek.com` | Middle East, Africa |
| China (Luxpower) | `https://server.luxpowertek.com` | China mainland |

### Data Scaling (CRITICAL)
| Type | Scaling | Example |
|------|---------|---------|
| Voltage (Inverter) | ÷100 | 5100 → 51.00V |
| Voltage (Battery Bank) | ÷10 | 539 → 53.9V |
| Voltage (Individual Battery) | ÷100 | 5394 → 53.94V |
| Voltage (Cell) | ÷1000 | 3364 → 3.364V |
| Current | ÷100 | 1500 → 15.00A |
| Frequency | ÷100 | 5998 → 59.98Hz |
| Temperature | Direct | 39 → 39°C |
| Power | Direct | 1030 → 1030W |
| Energy (API) | ÷10 | 184 → 18.4 kWh |

**WARNING**: Note different voltage scaling for battery bank vs individual batteries!

### Device Type Identification

There are two different "device type" concepts:

| Concept | Description | Values |
|---------|-------------|--------|
| **API `deviceType`** | Web API category for routing | 6=Inverter, 9=GridBOSS |
| **`HOLD_DEVICE_TYPE_CODE`** | Firmware model identifier (register 19) | Varies per model |

**Device Type Code Mapping:**
| Code | Family | Example Models |
|------|--------|----------------|
| 54, 2102 | EG4_OFFGRID | 12000XP (`SNA12K-US`) |
| 38 | EG4_OFFGRID | 6000XP |
| 2092 | EG4_HYBRID | 12KPV, 18KPV |
| 10284 | EG4_HYBRID | FlexBOSS18, FlexBOSS21 |
| 12 | LXP | LXP-EU 12K, LXP-LB-EU 12K |
| 44 | LXP | LXP-LB 10K models; some 18KPV units also report it |
| 50 | GridBOSS | GridBOSS (separate register set) |

**Registers across families:** inverter families share most register addresses, but not every unit, limit or value meaning. Never assume that a decode or a write range from one family holds for another, and treat the GridBOSS as its own register set. Check [docs/registers/FAMILIES.md](docs/registers/FAMILIES.md) before you add or change a register; [docs/registers/REGISTERS.md](docs/registers/REGISTERS.md) has the evidence grades.

**Feature Detection:**
```python
# Detect features based on inverter model
await inverter.detect_features()

# Check capabilities
inverter.supports_split_phase      # SNA series only
inverter.supports_volt_watt_curve  # PV/EU series
inverter.supports_parallel         # PV/EU series
inverter.model_family             # InverterFamily enum
inverter.device_type_code         # Raw code (54, 2092, 12)
```

See [docs/DEVICE_TYPES.md](docs/DEVICE_TYPES.md) for comprehensive documentation.

## Development Standards

### Code Quality Requirements
1. **Type Hints**: All functions must have complete type annotations
   - Use `from __future__ import annotations` for forward references
   - mypy strict mode enforced (`mypy src/pylxpweb/ --strict`)

2. **Async/Await**: All I/O operations must be async
   - Use `aiohttp` for HTTP requests
   - Use `asyncio.gather()` for concurrent operations
   - No blocking operations in async code

3. **Error Handling**:
   - Custom exceptions in `src/pylxpweb/exceptions.py`
   - Specific types: `AuthenticationError`, `ConnectionError`, `LuxpowerAPIError`
   - Proper exception hierarchy with contextual error messages

4. **Testing**:
   - Target: >90% code coverage (currently >81%)
   - Use `pytest` with `pytest-asyncio`
   - Mock external API calls in unit tests (`tests/unit/`)
   - Real API tests in `tests/integration/` (requires credentials)

5. **Code Style**:
   - Format: `ruff check --fix && ruff format`
   - Lint: `ruff check src/ tests/`
   - Google-style docstrings for all public APIs

### Pre-Commit Workflow (REQUIRED)
Before any commit, automatically run:
```bash
# 1. Format and lint
ruff check --fix && ruff format

# 2. Type checking
mypy src/pylxpweb/ --strict

# 3. Tests with coverage
pytest tests/unit/ --cov=pylxpweb --cov-report=term-missing

# All checks must pass before committing
```

## API Architecture

### Key Endpoints (Complete List)
**Authentication**:
- `POST /WManage/api/login` - Session duration: ~2 hours

**Discovery**:
- `POST /WManage/web/config/plant/list/viewer` - List stations
- `POST /WManage/api/inverterOverview/getParallelGroupDetails` - Device hierarchy (requires GridBOSS serial)
- `POST /WManage/api/inverterOverview/list` - Flat device list

**Runtime Data**:
- `POST /WManage/api/inverter/getInverterRuntime` - Real-time inverter data
- `POST /WManage/api/inverter/getInverterEnergyInfo` - Energy statistics
- `POST /WManage/api/battery/getBatteryInfo` - Battery bank + `batteryArray` with individual modules
- `POST /WManage/api/midbox/getMidboxRuntime` - GridBOSS data

**Control**:
- `POST /WManage/web/maintain/remoteRead/read` - Read parameters (127 registers max per call)
- `POST /WManage/web/maintain/remoteSet/write` - Write parameters

### API Call Pattern (Per Refresh Cycle)

**Station Discovery** (once per session): 4 calls
- 2x `/WManage/web/config/plant/list/viewer`
- 1x `/WManage/api/inverterOverview/list`
- 1x `/WManage/api/inverterOverview/getParallelGroupDetails` (if GridBOSS present)

**Data Refresh** (every 30 seconds): 3-4 calls per inverter
- 1x `/WManage/api/inverter/getInverterRuntime`
- 1x `/WManage/api/inverter/getInverterEnergyInfo`
- 1x `/WManage/api/battery/getBatteryInfo`
- 1x `/WManage/api/midbox/getMidboxRuntime` (if MID device present)

**Parameter Refresh** (hourly): 3 calls per inverter
- 1x read registers 0-127
- 1x read registers 127-254
- 1x read registers 240-367

**Total API calls for 1 inverter + 1 MID device**:
- Discovery: 4 calls (once)
- Per cycle: 7 calls (4 data + 3 parameters)
- Per hour: ~487 calls (4 + 120×4 + 3)

### Session Management & Error Handling
- **Session**: Cookie-based (`JSESSIONID`), ~2 hour expiration
- **Auto-reauthentication**: Automatic on 401/403 responses
- **Transient Error Retry**: Automatic retry with exponential backoff
  - Errors: `DATAFRAME_TIMEOUT`, `TIMEOUT`, `BUSY`, `DEVICE_BUSY`, `COMMUNICATION_ERROR`
  - Max retries: 3 attempts (configurable via `MAX_TRANSIENT_ERROR_RETRIES`)
  - Backoff: 1s → 2s → 4s → 8s (exponential with jitter, max 60s)
  - Non-transient errors (e.g., `apiBlocked`) fail immediately
- **Session injection**: Supported (Platinum tier requirement)

## Implementation Patterns

### Property-Based API (CRITICAL)

**ALL raw Pydantic models are private** - users must access data via properly-scaled properties:

```python
# ✅ CORRECT: Use properties (automatically scaled)
await inverter.refresh()
voltage = inverter.grid_voltage_r  # Returns 241.8V (÷10 applied)
frequency = inverter.grid_frequency  # Returns 59.98Hz (÷100 applied)
power = inverter.pv_total_power  # Returns 1500W (no scaling)

# ❌ WRONG: Access raw data (private, not scaled)
voltage = inverter._runtime.vacr / 10  # Private attribute, manual scaling
```

**Benefits**:
- **Clear API**: Only ONE way to access data (via properties)
- **Type Safety**: All properties return properly typed values (`float`, `int`, `str`, `bool`)
- **Defensive**: All properties handle `None` gracefully with sensible defaults
- **No Confusion**: Users can't accidentally use wrong scaling factors

**Property Organization**:
- `BaseInverter`: ~40 properties via `InverterRuntimePropertiesMixin` (PV, grid, battery, temps, etc.)
- `MIDDevice`: ~50 properties via `MIDRuntimePropertiesMixin` (grid, UPS, loads, smart ports, etc.)
- `Battery`: ~20 properties (voltage, current, temps, cell data, etc.)
- `BatteryBank`: ~10 properties (aggregate bank data)
- `ParallelGroup`: ~12 properties (today/lifetime energy data)

See [Property Reference](docs/PROPERTY_REFERENCE.md) for complete list.

### Factory Pattern (Device Loading)
```python
# Load all stations
stations = await Station.load_all(client)

# Load specific station
station = await Station.load(client, plant_id=12345)

# Access devices - ALL properties properly scaled
for inverter in station.all_inverters:
    await inverter.refresh()  # Concurrent: runtime + energy + battery

    # Use properties (automatically scaled)
    print(f"PV: {inverter.pv_total_power}W")
    print(f"Battery: {inverter.battery_soc}% @ {inverter.battery_voltage}V")
    print(f"Grid: {inverter.grid_voltage_r}V @ {inverter.grid_frequency}Hz")

    # Access battery bank aggregate data
    if inverter.battery_bank:
        print(f"Capacity: {inverter.battery_bank.max_capacity} Ah")
        print(f"SOC: {inverter.battery_bank.soc}%")

        # Access individual batteries
        for battery in inverter.battery_bank.batteries:
            print(f"Battery {battery.battery_index + 1}:")
            print(f"  Voltage: {battery.voltage}V")  # Properly scaled
            print(f"  Current: {battery.current}A")  # Properly scaled
            print(f"  SOC: {battery.soc}%")
```

### Concurrent Operations
```python
# Station refresh - all devices concurrently
await station.refresh_all_data()

# Inverter refresh - runtime, energy, battery concurrently
await inverter.refresh()

# ParallelGroup refresh - all inverters + MID device + energy concurrently
await group.refresh()
```

## Critical Implementation Notes

### 1. Parallel Group Detection
The `getParallelGroupDetails` endpoint requires a **GridBOSS serial number** (not station ID):
```python
# WRONG: Using station ID
await client.api.devices.get_parallel_group_details(str(station.id))  # ❌ userSnDismatch

# CORRECT: Using GridBOSS serial
gridboss_serial = "4524850115"  # deviceType == 9
await client.api.devices.get_parallel_group_details(gridboss_serial)  # ✅
```

**Graceful Handling**: If no GridBOSS found, devices treated as standalone (no errors).

### 2. Battery Voltage Scaling (CRITICAL!)
Different scaling factors for different battery data:
- **Battery Bank aggregate**: ÷10 (e.g., 539 → 53.9V)
- **Individual Battery**: ÷100 (e.g., 5394 → 53.94V)
- **Cell Voltage**: ÷1000 (e.g., 3364 → 3.364V)

**Rationale**: API returns different precision for aggregate vs individual data.

### 3. BatteryBank Design Decision
- **Purpose**: Represents aggregate battery system data (total capacity, charge/discharge power, overall SOC)
- **Data Source**: Created from `getBatteryInfo` response header
- **Structure**: Contains `batteries[]` list of individual Battery objects
- **Home Assistant**: Entities not currently generated (aggregate data available via inverter sensors)
- **Properties**: `status`, `soc`, `voltage`, `charge_power`, `discharge_power`, `max_capacity`, `current_capacity`, `battery_count`

### 4. GridBOSS/MID Devices
- Device type: `deviceType == 9`
- Use separate endpoint: `getMidboxRuntime` (not `getInverterRuntime`)
- Assigned to `parallel_group.mid_device` property
- Standard inverter endpoints return no data for GridBOSS

### 5. Parameter Reading
API limit: **127 registers per call**. For full parameter range, make 3 calls:
```python
# Standard 3-range approach (per HA integration)
params1 = await inverter.read_parameters(0, 127)    # Base parameters
params2 = await inverter.read_parameters(127, 127)  # Extended 1
params3 = await inverter.read_parameters(240, 127)  # Extended 2
```

## Testing Strategy

### Test Organization
```
tests/
├── unit/ (288 tests)
│   ├── endpoints/ - API endpoint tests
│   ├── devices/ - Device hierarchy tests
│   │   ├── inverters/ - BaseInverter, GenericInverter, HybridInverter
│   │   ├── batteries/ - Battery class
│   │   ├── mid/ - MIDDevice
│   │   ├── test_battery_bank.py - BatteryBank (13 tests)
│   │   └── test_station.py, test_parallel_group.py
│   └── samples/ - Real API responses (committed)
└── integration/ - Live API tests (requires credentials in .env)
```

### Sample Data Strategy
- Real API samples copied from `research/` directory to `tests/unit/*/samples/`
- Samples committed (not gitignored)
- Pydantic model validation ensures correctness
- **CRITICAL**: Do not reference `research/` in production code

### Integration Test Credentials
```bash
# .env file (gitignored)
LUXPOWER_USERNAME=your_username
LUXPOWER_PASSWORD=your_password
LUXPOWER_BASE_URL=https://monitor.eg4electronics.com

# Run integration tests
pytest tests/integration/ -v -m integration
```

### Modbus Register Map Validation

**Purpose**: Validate that local Modbus readings match EG4 Cloud API values to ensure register map correctness.

**Projects Involved**:
- `pylxpweb` (`/Users/bryanli/Projects/joyfulhouse/python/pylxpweb/`) - Modbus register maps and data parsing
- `eg4_web_monitor` (`/Users/bryanli/Projects/joyfulhouse/homeassistant-dev/eg4_web_monitor/`) - HA integration using pylxpweb

**Test Environment**:
- Docker container: `homeassistant-dev` (Home Assistant with EG4 integration)
- Config modes: `config/` (cloud), `config-local/` (local Modbus), `config-hybrid/` (both)
- Switch modes: `./scripts/eg4-switch-mode.sh [cloud|local|hybrid]`

**Validation Script** (run from `homeassistant-dev/`):
```bash
# Export credentials from .env files
eval "$(grep -E '^[a-zA-Z_][a-zA-Z0-9_]*=' eg4_web_monitor/.env | grep -v '^#')"
eval "$(grep -E '^[a-zA-Z_][a-zA-Z0-9_]*=' ../python/pylxpweb/.env | grep -v '^#')"
export HA_BASE_URL HA_LONG_LIVED_TOKEN LUXPOWER_USERNAME LUXPOWER_PASSWORD

# Compare HA sensors (from local Modbus) with Cloud API
uv run python3 << 'EOF'
import asyncio, os, sys, aiohttp
sys.path.insert(0, "../python/pylxpweb/src")
from pylxpweb import LuxpowerClient

async def main():
    # Fetch HA sensor states via REST API
    async with aiohttp.ClientSession() as session:
        headers = {"Authorization": f"Bearer {os.environ['HA_LONG_LIVED_TOKEN']}"}
        async with session.get(f"{os.environ['HA_BASE_URL']}/api/states", headers=headers) as resp:
            ha_data = await resp.json()

    # Fetch Cloud API values
    async with LuxpowerClient(
        os.environ["LUXPOWER_USERNAME"],
        os.environ["LUXPOWER_PASSWORD"],
        base_url="https://monitor.eg4electronics.com"
    ) as client:
        login = await client.login()
        for plant in login.plants:
            for inv in plant.inverters:
                energy = await client._request("POST", "/WManage/api/inverter/getInverterEnergyInfo",
                                               data={"serialNum": inv.serialNum})
                # Compare cloud vs HA values...

asyncio.run(main())
EOF
```

**Key Validations** (validated 2025-02):
| Metric | Cloud API Field | HA Sensor | Scale |
|--------|-----------------|-----------|-------|
| Battery Voltage | `vBat` | `battery_voltage` | ÷10 (cV→V) |
| Battery SOC | `soc` | `state_of_charge` | Direct (%) |
| Grid Frequency | `fac` | `grid_frequency` | ÷100 (cHz→Hz) |
| Energy Today | `todayYielding` | `yield` | Direct (kWh) |
| Energy Total | `totalYielding` | `yield_lifetime` | ÷10 (×10→kWh) |

**32-bit Register Format** (auto little-endian via `__post_init__`):
- All 32-bit `RegisterField` values auto-set `little_endian=True`
- Format: Low word at base address, high word at base+1
- Example: `RegisterField(46, 32, ScaleFactor.SCALE_10)` reads regs 46-47 as LE

### Test Fixtures (Pydantic Models)
Use `model_construct()` to bypass validation for test data:
```python
# Correct approach for test fixtures
device = InverterOverviewItem.model_construct(
    serialNum="1234567890",
    statusText="Online",
    deviceType=6,
    # ... all required fields
)
```

## Research Materials (REFERENCE ONLY)

The `research/` directory contains reference materials and should **NEVER** be:
- Included in test execution or discovery
- Referenced by production code imports
- Included in documentation generation
- Included in package building/distribution

**Proper Usage**:
- Copy sample data to `tests/unit/*/samples/` for fixtures
- Reference for understanding API behavior
- Compare implementation approaches

## Package Structure

```
pylxpweb/
├── docs/                   # Project documentation
│   ├── api/                # API endpoint documentation
│   ├── claude/             # Claude Code session notes (gitignored)
│   └── inverters/          # Device-specific documentation
├── src/pylxpweb/           # Main package
│   ├── __init__.py
│   ├── client.py           # LuxpowerClient
│   ├── endpoints/          # API endpoints (plants, devices, control)
│   ├── devices/            # Device hierarchy
│   │   ├── station.py      # Station (top-level)
│   │   ├── parallel_group.py  # ParallelGroup
│   │   ├── battery_bank.py    # BatteryBank (aggregate)
│   │   ├── battery.py         # Battery (individual)
│   │   ├── mid_device.py      # MIDDevice (GridBOSS)
│   │   └── inverters/         # BaseInverter, GenericInverter, HybridInverter
│   ├── models.py           # Pydantic data models
│   ├── constants/          # Modular constants package
│   │   ├── __init__.py        # Re-exports (backward compatible)
│   │   ├── api.py             # HTTP codes, device types, retry config
│   │   ├── devices.py         # Device constants, timezone parsing
│   │   ├── locations.py       # Timezone, country, region mappings
│   │   ├── registers.py       # Hold/input register definitions
│   │   └── scaling.py         # ScaleFactor enum, scaling functions
│   └── exceptions.py       # Custom exceptions
├── tests/                  # Test suite (550+ tests)
│   ├── unit/               # Unit tests (492 tests, mock API)
│   └── integration/        # Integration tests (58 tests, live API)
├── research/               # REFERENCE ONLY (not in package)
└── pyproject.toml          # Package config (uv-based)
```

## CI/CD Pipeline

### GitHub Actions Workflows

**CI Workflow** (`.github/workflows/ci.yml`):
- Triggers: PRs only (not on merge to main - eliminates redundant runs)
- Jobs: Lint & Type Check (parallel), Unit Tests (parallel) → Integration Tests → CI Success
- Python: 3.13 via `uv python install 3.13`
- Integration tests skip for Dependabot PRs (no secret access)

**Release Workflow** (`.github/workflows/release.yml`):
- Triggers: Version tags (e.g., `v0.3.5`)
- Auto-creates GitHub releases with changelog from CHANGELOG.md
- Triggers publish workflow automatically

**Publish Workflow** (`.github/workflows/publish.yml`):
- Triggers: GitHub releases (`published`), manual dispatch
- Flow: Build → TestPyPI → PyPI (no redundant testing, trusts PR checks)
- OIDC authentication (no API tokens required)
- Trusted publishers configured on PyPI/TestPyPI

**Dependabot** (`.github/dependabot.yml`):
- GitHub Actions: Weekly updates (Mondays), max 5 PRs
- Python (uv): Weekly updates (Mondays), max 10 PRs
- Groups: `development-dependencies` and `production-dependencies`

**Branch Protection**:
- Require PR before merging (no direct commits to main)
- Require 'CI Success' status check
- Require branches up-to-date before merge
- Dismiss stale reviews on new commits
- Enforce for admins
- Block force pushes and deletions

### GitHub Secrets Required
- `LUXPOWER_USERNAME` - API username for integration tests
- `LUXPOWER_PASSWORD` - API password
- `LUXPOWER_BASE_URL` - API base URL

## Current Implementation Status (v0.3.5)

### Completed Features ✅
- **API Coverage**: Complete endpoint coverage (auth, discovery, runtime, control)
- **Device Hierarchy**: Station, ParallelGroup, Inverter, BatteryBank, Battery, MIDDevice
- **Property-Based API**: ALL raw data private, ~150+ properly-scaled properties across all device types
- **Feature Detection**: Multi-layer model identification (device type code, HOLD_MODEL, runtime probing)
- **Model Families**: SNA, PV Series, LXP-EU with automatic feature exposure
- **Parallel Groups**: Proper detection using GridBOSS serial number + pre-fetched energy data
- **BatteryBank**: Aggregate battery data with individual battery array
- **Control Operations**: Read/write parameters, control functions
- **Concurrent Operations**: Station, Inverter, ParallelGroup refresh
- **Type Safety**: mypy strict mode, Pydantic v2 models
- **Test Coverage**: 550 tests (492 unit + 58 integration), 80.67% coverage
- **Documentation**: Comprehensive usage guide, property reference, device types guide
- **CI/CD**: Automated release pipeline (tag → release → publish to PyPI)
- **Modular Constants**: Organized package structure for better maintainability

### Recent Changes (2025-11-22)

**v0.3.5 - Integration Test Optimizations & Battery Fixes**:
- Pre-fetch parallel group energy data on station load (fixes 0.00 kWh initial display)
- Corrected battery property scaling (`charge_max_current`, `charge_voltage_ref`)
- Rounded battery capacity percentage to nearest integer (82.857...% → 83%)
- Split constants.py (1789 lines) into modular package (5 files, better organized)
- Added 58 property mixin tests (coverage: 73.79% → 80.67%)
- Centralized integration test fixtures with 500ms API throttling
- Module-level imports in property mixins (eliminates per-call overhead)
- Extracted `_is_cache_expired()` helper method

**v0.3.4 - CI/CD Workflow Optimizations**:
- CI workflow only runs on PRs (eliminates redundant runs on merge to main)
- Release workflow auto-creates GitHub releases from version tags
- Publish workflow trusts PR checks (no redundant testing)
- Branch protection configured (require PR, CI Success, up-to-date branches)
- Faster releases: 17 min → 7 min (10 min savings)

**Benefits**:
- Parallel group energy sensors show immediate values (not 0.00 kWh)
- Better battery property accuracy with correct scaling
- Cleaner percentage display (no excessive decimals)
- More maintainable constants structure
- Comprehensive property mixin test coverage
- Reliable integration tests (no rate limiting)
- Automated release process

### Known Limitations
- **Low-Level API**: Direct API access still returns raw scaled integers (use device objects instead)
- **Parallel Groups**: May not be detected if no GridBOSS present (graceful degradation)
- **Parameter Ranges**: Requires 3 separate API calls (127 register limit per call)

## Inter-Session Context

### Current Branch
- `main`
- Status: ✅ All features complete, v0.3.5 released to PyPI

### Design Decisions & Rationale
1. **Property-Based API**: ALL raw Pydantic models private, users access via properties only. Eliminates scaling confusion, provides type safety, graceful None handling.
2. **Mixin Pattern**: Properties organized in separate mixin files (`InverterRuntimePropertiesMixin`, `MIDRuntimePropertiesMixin`) to keep code maintainable.
3. **BatteryBank as separate class**: Represents aggregate data from `getBatteryInfo` header, distinct from individual battery modules in `batteryArray`
4. **No BatteryBank HA entities**: Aggregate data accessible via inverter sensors, avoids excessive entity count
5. **Parallel Group detection**: Requires GridBOSS serial (deviceType == 9), graceful fallback if not found
6. **Voltage scaling differences**: API uses different precision for aggregate (÷10) vs individual (÷100) battery data - properties handle this automatically
7. **Session injection**: Supported for HA Platinum tier compliance
8. **Multi-layer Feature Detection**: Device type code (reg 19) → Model family → Runtime probing. Conservative defaults for unknown models, graceful degradation.
9. **Device Type Code vs API deviceType**: These are different concepts - API deviceType (6/9) routes requests, HOLD_DEVICE_TYPE_CODE identifies specific model variant

### Important Commands
```bash
# Development
uv sync --all-extras --dev
uv run pytest tests/unit/
uv run mypy src/pylxpweb/ --strict
uv run ruff check --fix && uv run ruff format

# Integration tests (requires .env)
uv run pytest tests/integration/ -v -m integration

# Coverage
uv run pytest tests/unit/ --cov=pylxpweb --cov-report=term-missing

# Package building
uv build
uv run twine check dist/*
```

## Documentation Requirements

### API Documentation
Keep `docs/api/LUXPOWER_API.md` updated with:
- New endpoint discoveries
- Request/response schemas
- Data scaling reference
- Error codes and handling
- Example requests/responses

### Session Notes
Store Claude Code session documentation in `docs/claude/` (gitignored):
- Implementation summaries
- Analysis reports
- Session histories
- Optimization recommendations

### Code Documentation
- Google-style docstrings for all public APIs
- Inline comments for complex logic
- Type hints throughout (enforced by mypy strict)

## Release Process

1. Update version in `pyproject.toml` (and `uv lock`; `__init__.py` derives the
   version via importlib metadata)
2. Update `CHANGELOG.md` with version notes
3. Open a release PR and wait for `CI Success`
4. **Merge the release PR with "Create a merge commit" — NEVER squash or
   rebase.** The publish workflow's provenance binding requires the tagged
   commit to be a two-parent merge commit whose second parent is the CI-tested
   PR head (see `.github/WORKFLOWS.md`); a squashed release PR fails the
   `bind-build-attest` job with "tag commit must have exactly two parents".
5. Tag the merge commit (`git tag vX.Y.Z && git push origin vX.Y.Z`)
6. Create/publish the GitHub release for the tag (triggers publish workflow)
7. Workflow: Build → TestPyPI → PyPI (OIDC authentication)

## Security & Privacy

### Sensitive Information Policy

**CRITICAL**: Never commit sensitive information to the repository unless it's in `.gitignore`.

**Prohibited in committed files**:
- Real street addresses or physical locations
- Actual serial numbers (use placeholder values like "1234567890", "0000000000")
- Passwords or credentials
- API keys or tokens
- Personal identifiable information (PII)

**Safe Practices**:
- Use `.env` file for credentials (gitignored)
- Use placeholder serial numbers in documentation
- Redact addresses in sample API responses (use "123 Example St" or similar)
- Use fake plant names (e.g., "Test Station", "Demo Plant")
- Sanitize all examples and test fixtures before committing

**Example - Safe Documentation**:
```python
# ✅ CORRECT: Placeholder values
serial_number = "1234567890"
plant_name = "Example Station"
location = "123 Main St, Anytown, USA"

# ❌ WRONG: Real values
serial_number = "45..."  # Serial number of an actual device
plant_name = "6245 N WILLARD"  # Real address
```

**Before committing**:
1. Review all changes for sensitive data
2. Check documentation examples
3. Verify test fixtures are sanitized
4. Ensure `.env` and secrets are gitignored

## Best Practices

### When Adding New Features
1. Start with API endpoint discovery/testing
2. Add Pydantic model for response data
3. Implement endpoint method with type hints
4. Add comprehensive unit tests
5. Add integration test (if applicable)
6. Update documentation
7. Run full quality checks before commit

### When Fixing Bugs
1. Write failing test reproducing bug
2. Implement fix
3. Verify test now passes
4. Add regression test if needed
5. Update documentation if behavior changes

### When Reviewing Code
1. Check type hints completeness
2. Verify async/await usage
3. Confirm error handling
4. Review test coverage
5. Validate documentation updates

### When Commenting on GitHub Issues
1. **Never tag users without verification** - Don't assume who reported an issue based on related issues
2. If the error came from the current user's terminal/conversation, don't tag external usernames
3. Only tag users if they explicitly reported the issue in that specific GitHub issue
4. When in doubt, don't tag anyone - let the issue notifications handle it

---

**Remember**: This is a standalone library usable beyond Home Assistant. Keep HA-specific features (entity platforms, config flow, data coordinators) in the HA integration, not in pylxpweb.
