#!/usr/bin/env python3
"""Execute WPS + WRF on local or remote server.

Usage:
    from executor import create_executor
    from provider_wrf import run_wrf

    exe = create_executor(config)
    exe.connect()
    result = run_wrf(exe, config, trial_index=0)
    print(result["wrfout_files"])
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from executor import Executor


def run_wrf(
    exe: Executor,
    config: dict,
    case_id: str = "wrf_case",
    trial_index: int | None = None,
    config_dir: str = "",
) -> dict:
    """Execute complete WPS + WRF pipeline.

    Args:
        exe: Executor instance (already connected)
        config: user_config dict with paths, env, mode
        case_id: identifier for this case
        trial_index: if set, archive output to trial_{index:03d}/
        config_dir: local path to generated namelist files

    Returns:
        {"status": "succeeded"|"failed", "wrfout_count": int,
         "wrfout_domains": [int], "wrf_run_dir": str,
         "trial_archive": str, "wrfout_files": [str],
         "message": str}
    """
    paths = config.get("paths", {})
    wps_dir = paths.get("wps_dir", "")
    wrf_run = paths.get("wrf_run_dir", paths.get("wrf_dir", ""))
    era5_dir = paths.get("era5_dir", "")
    geog_path = paths.get("geog_data_path", "")

    if not wps_dir or not wrf_run:
        return {"status": "failed", "message": "WPS or WRF run directory not configured"}

    # ── Upload namelist files if config_dir provided ──
    if config_dir:
        _ensure_wps_namelist(exe, config_dir, wps_dir, geog_path)
        cdir = Path(config_dir)
        for fname in ["namelist.wps", "namelist.input"]:
            src = cdir / fname
            if src.exists():
                dst_wps = f"{wps_dir}/namelist.wps"
                dst_wrf = f"{wrf_run}/namelist.input"
                if fname == "namelist.wps":
                    exe.upload_file(src, dst_wps)
                else:
                    exe.upload_file(src, dst_wrf)

    # ── Clean previous runs ──
    exe.execute(f"rm -f {wps_dir}/met_em.d0* 2>/dev/null; true")
    exe.execute(f"rm -f {wrf_run}/wrfout_d0* {wrf_run}/wrfinput_d0* {wrf_run}/wrfbdy_d0* {wrf_run}/rsl.error.* {wrf_run}/rsl.out.* 2>/dev/null; true")

    # ── WPS: link ERA5, run geogrid + ungrib + metgrid ──
    if era5_dir:
        exe.execute(f"rm -f {wps_dir}/GRIBFILE.* 2>/dev/null; true")
        exe.execute(f"mkdir -p /tmp/era5_wps && cp {era5_dir}/*.grib /tmp/era5_wps/")
        exe.execute(f"cd {wps_dir} && ./link_grib.csh /tmp/era5_wps/")

    ec, _, _ = exe.execute(f"cd {wps_dir} && ./geogrid.exe && ./ungrib.exe && ./metgrid.exe")
    if ec != 0:
        return {"status": "failed", "message": "WPS execution failed (geogrid/ungrib/metgrid)"}

    _, met_out, _ = exe.execute(f"ls {wps_dir}/met_em.d0* 2>/dev/null | wc -l")
    met_em_count = int(met_out.strip()) if met_out.strip().isdigit() else 0
    if met_em_count == 0:
        return {"status": "failed", "message": "WPS: no met_em files produced"}

    # ── Link met_em to WRF run dir ──
    exe.execute(f"cd {wrf_run} && ln -sf {wps_dir}/met_em.d0* ./ 2>/dev/null; true")

    # ── CAMtr symlink (if needed) ──
    camtr_src = paths.get("camtr_source", "")
    if camtr_src:
        exe.execute(f"test -e {wrf_run}/CAMtr_volume_mixing_ratio || ln -sf {camtr_src} {wrf_run}/CAMtr_volume_mixing_ratio")

    # ── real.exe ──
    ec, _, _ = exe.execute(f"cd {wrf_run} && rm -f wrfinput_d0* wrfbdy_d0* 2>/dev/null && ./real.exe 2>&1")
    _, wrfinput_out, _ = exe.execute(f"ls {wrf_run}/wrfinput_d0* 2>/dev/null")
    if "wrfinput_d01" not in wrfinput_out:
        return {"status": "failed", "message": "WRF real.exe failed to produce wrfinput"}

    # ── wrf.exe (background, then poll) ──
    mpi_ranks = config.get("mpi_ranks", 4)
    exe.execute(
        f"cd {wrf_run} && rm -f rsl.error.* rsl.out.* && "
        f"nohup mpirun -n {mpi_ranks} ./wrf.exe > wrf_stdout.log 2>&1 &"
    )
    time.sleep(5)

    # Poll until completion
    wpat = f"{wrf_run}/wrfout_d0*"
    timeout = config.get("wrf_timeout_seconds", 86400)  # 24h default
    deadline = time.time() + timeout

    while time.time() < deadline:
        time.sleep(30)
        _, proc_out, _ = exe.execute("ps aux | grep wrf.exe | grep -v grep | wc -l")
        procs = int(proc_out.strip()) if proc_out.strip().isdigit() else 0
        _, rsl_out, _ = exe.execute(f"grep -c 'SUCCESS COMPLETE' {wrf_run}/rsl.error.0000 2>/dev/null")
        success = int(rsl_out.strip()) if rsl_out.strip().isdigit() else 0
        if success > 0:
            break
        if procs == 0:
            _, err_out, _ = exe.execute(f"grep -i 'FATAL\\|Error' {wrf_run}/rsl.error.0000 2>/dev/null | tail -3")
            return {"status": "failed", "message": f"WRF crashed: {err_out.strip()[:200]}"}

    if time.time() >= deadline:
        return {"status": "failed", "message": "WRF timed out"}

    # ── Detect domains ──
    _, domain_out, _ = exe.execute(f"ls {wpat} 2>/dev/null | sed 's/.*wrfout_d//' | cut -c1-2 | sort -u")
    domains = [int(x) for x in domain_out.strip().split("\n") if x.strip().isdigit()]

    _, count_out, _ = exe.execute(f"ls {wpat} 2>/dev/null | wc -l")
    wrfout_count = int(count_out.strip()) if count_out.strip().isdigit() else 0

    # ── Archive to trial subdirectory ──
    trial_archive = ""
    wrfout_files: list[str] = []
    if trial_index is not None:
        trial_dir = f"{wrf_run}/trial_{trial_index:03d}"
        exe.execute(f"mkdir -p {trial_dir}")
        exe.execute(f"cp {wpat} {trial_dir}/ 2>/dev/null; true")
        exe.execute(f"cp {wrf_run}/rsl.error.* {trial_dir}/ 2>/dev/null; true")
        exe.execute(f"cp {wrf_run}/wrf_stdout.log {trial_dir}/ 2>/dev/null; true")
        exe.execute(f"cp {wrf_run}/namelist.input {trial_dir}/ 2>/dev/null; true")
        trial_archive = trial_dir

    _, fout, _ = exe.execute(f"ls {wpat} 2>/dev/null")
    wrfout_files = [f.strip() for f in fout.split("\n") if f.strip()]

    return {
        "status": "succeeded",
        "wrfout_count": wrfout_count,
        "wrfout_domains": domains,
        "wrf_run_dir": wrf_run,
        "trial_archive": trial_archive,
        "wrfout_files": wrfout_files,
        "message": f"WRF completed: {wrfout_count} wrfout files, domains {domains}",
    }


def _ensure_wps_namelist(exe: Executor, config_dir: str, wps_dir: str, geog_path: str):
    """If no namelist.wps in config_dir, generate a minimal one using geog_data_path."""
    wps_nl = Path(config_dir) / "namelist.wps"
    if wps_nl.exists():
        return
    # Write minimal WPS namelist
    content = f"""&share
 wrf_core = 'ARW'
 max_dom = 4
 start_date = '2025-01-08_00:00:00','2025-01-08_00:00:00','2025-01-08_00:00:00','2025-01-08_00:00:00'
 end_date = '2025-01-08_03:00:00','2025-01-08_03:00:00','2025-01-08_03:00:00','2025-01-08_03:00:00'
 interval_seconds = 3600
 io_form_geogrid = 2
/
&geogrid
 parent_id = 1,1,2,3
 parent_grid_ratio = 1,3,3,3
 i_parent_start = 1,31,31,31
 j_parent_start = 1,31,31,31
 e_we = 91,91,91,91
 e_sn = 91,91,91,91
 geog_data_res = 'default','default','default','default'
 dx = 27000
 dy = 27000
 map_proj = 'lambert'
 ref_lat = 30.714
 ref_lon = 103.85
 truelat1 = 30.714
 truelat2 = 30.714
 stand_lon = 103.85
 geog_data_path = '{geog_path}'
/
&ungrib
 out_format = 'WPS'
 prefix = 'FILE'
/
&metgrid
 fg_name = 'FILE'
 io_form_metgrid = 2
/
"""
    wps_nl.write_text(content)
