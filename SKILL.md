---
name: wrf-run
description: "Submit WRF simulations using natural language. Generates namelist, runs WPS+WRF on local or remote server."
allowed-tools: Bash, Read, Write
keywords: WRF, simulation, run, WPS, weather, model, submit, execute
---

# wrf-run Skill

Submit WRF simulations with natural language. Works on both local Linux machines and remote servers.

Requires: WRF+WPS pre-compiled on the target machine (use `/wrf-install` if not yet installed).

## First Run: Configuration

When `/wrf-run` is invoked for the first time, it guides the user through configuration:

1. Ask: "Is WRF installed on this machine, or on a remote server?"
   - **Local**: WRF is on the current Linux machine
   - **Remote**: WRF is accessible via SSH

2. If **Remote**:
   - Ask for: host IP, username, port (default 22)
   - Ask for: password or SSH key path
   - Register the server in ssh-skill (`ssh_config_manager_v3.py create`)
   - If ssh-skill is not installed, tell user: "Run: `git clone <ssh-skill-repo> ~/.claude/skills/ssh-skill` then reply 'done'."
   - Test connection

3. Ask for paths (use provided defaults if user skips):
   - WRF installation directory (contains `main/wrf.exe`)
   - WRF run directory (usually `WRF/test/em_real`)
   - WPS directory (contains `geogrid.exe`, `ungrib.exe`, `metgrid.exe`)
   - ERA5 data directory (contains `.grib` files)
   - GEOG static data path
   - netCDF library path (optional, for LD_LIBRARY_PATH)
   - MPICH binary path (optional)
   - Number of MPI ranks (default: 4)

4. Save to `config/user_config.json`.

## Simulation Submission

Once configured, the user can submit simulations:

1. User provides natural language, e.g.:
   > "Run WRF for Chengdu area, 2025-01-08 00:00 to 03:00 UTC, 4 domains at 27km/9km/3km/1km"
   
   Or structured params:
   > "WRF simulation: start=2025-01-08_00, end=2025-01-08_03, dx=[27000,9000,3000,1000], center=(30.7,103.85)"

2. The Skill:
   a. Parses the request into parameters (center lat/lon, grid, time, physics)
   b. Calls `config_generator.generate_namelists(params)` → produces namelist files
   c. Calls `provider_wrf.run_wrf(exe, config, case_id)` → runs WPS + WRF on target
   d. Reports progress and results

3. After completion, report:
   - Number of wrfout files and domains
   - File sizes
   - WRF run directory for accessing output
   - How to monitor: `ssh user@host 'tail -f ~/Build_WRF/WRF/test/em_real/rsl.error.0000'`

## Key Rules

- **io_form**: Always `io_form_history=1` (readable wrfout), `io_form_input=2, io_form_boundary=2` (must stay 2)
- **ERA5 linking**: Copy all grib files to a temp directory, call `link_grib.csh` ONCE
- **CAMtr**: Symlink `CAMtr_volume_mixing_ratio` if CLWRF chemistry is compiled
- **LD_LIBRARY_PATH**: Must be set before every WRF command (non-interactive SSH doesn't source .bashrc)
- **MPI**: Use `mpirun -n N` with env variables propagated
- **All SSH** through ssh-skill only (daemon-based persistent connections)

## Files

| Path | Purpose |
|------|---------|
| `scripts/executor.py` | LocalExecutor + RemoteExecutor |
| `scripts/config_generator.py` | Namelist generation from params |
| `scripts/provider_wrf.py` | WPS + real.exe + wrf.exe execution |
| `config/user_config.json` | User's server + path configuration |
| `config/templates/` | Namelist template files |
